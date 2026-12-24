from collections import defaultdict
from copy import copy
from itertools import groupby

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.db.models import Avg, Count, Prefetch, Q
from django.db.models.functions import Coalesce
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter
from dynamic_preferences.api.serializers import PreferenceSerializer
from dynamic_preferences.api.viewsets import PerInstancePreferenceViewSet
from push_notifications.api.rest_framework import WebPushDeviceViewSet as BaseWebPushDeviceViewSet
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.fields import DateTimeField
from rest_framework.generics import CreateAPIView, GenericAPIView, get_object_or_404, ListAPIView, RetrieveUpdateAPIView
from rest_framework.mixins import ListModelMixin
from rest_framework.permissions import AllowAny, BasePermission, IsAdminUser
from rest_framework.response import Response
from rest_framework.reverse import reverse
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet, ModelViewSet, ReadOnlyModelViewSet

from actionlog.models import ActionLogEntry
from actionlog.visibility import visible_actions
from adjallocation.models import DebateAdjudicator, PreformedPanel
from adjallocation.preformed import update_or_create_preformed_panels
from adjfeedback.models import AdjudicatorFeedback
from availability.models import RoundAvailability
from breakqual.models import BreakCategory
from breakqual.views import GenerateBreakMixin
from checkins.consumers import CheckInEventConsumer
from checkins.models import Event
from checkins.utils import create_identifiers, get_unexpired_checkins
from draw.models import Debate, DebateTeam, TeamSideAllocation
from options.models import TournamentPreferenceModel
from participants.models import Adjudicator, Institution, Person, Speaker, SpeakerCategory, Team
from results.models import BallotSubmission, SpeakerScore, TeamScore
from standings.base import StandingsError
from standings.speakers import SpeakerStandingsGenerator
from standings.teams import TeamStandingsGenerator
from tournaments.mixins import TournamentFromUrlMixin
from tournaments.models import Round, Tournament
from users.permissions import get_permissions, Permission
from users.permissions import has_permission as user_has_permission
from utils.channels import group_send_on_commit
from venues.models import Venue, VenueCategory, VenueConstraint

from . import serializers
from .fields import ParticipantAvailabilityForeignKeyField
from .mixins import AdministratorAPIMixin, APILogActionMixin, PublicAPIMixin, RoundAPIMixin, TournamentAPIMixin, TournamentPublicAPIMixin
from .permissions import IsAdminOrReadOnly, PerTournamentPermissionRequired, PublicPreferencePermission, URLKeyAuthentication
from .query_serializers import (
    ActionLogParamsSerializer, AdjudicatorParamsSerializer, AvailabilitiesParamsSerializer, BallotParamsSerializer, FeedbackParamsSerializer, FeedbackQuestionParamsSerializer,
    InstitutionParamsSerializer, SpeakerRoundStandingsRoundsParamsSerializer, SpeakerStandingsParamsSerializer, StandingsParamsSerializer,
    TeamStandingsParamsSerializer,
)
from .schema import RelationshipUpdateSchema


tournament_parameter = OpenApiParameter('tournament_slug', description="The tournament's slug", type=str, location="path")
round_parameters = [
    tournament_parameter,
    OpenApiParameter('round_seq', description="The round's sequence number", type=int, location="path"),
]
debate_parameters = [
    *round_parameters,
    OpenApiParameter('debate_pk', description="The debate's primary key", type=int, location="path"),
]
id_parameter = OpenApiParameter('id', description="The object's primary key", type=int, location="path")

venue_constraint_patch_description = (
    "Remove venue constraints by supplying venue category URLs. "
    "Adding and removing constraints for the same category in one request is rejected."
)
participant_patch_description = (
    "Changing an affiliation does not add or remove conflicts. "
    "Adding and removing the same conflict in one request is rejected. " +
    venue_constraint_patch_description
)


@extend_schema(tags=['root'], summary="API root")
class APIRootView(GenericAPIView):
    permission_classes = [AllowAny]
    name = "API Root"
    serializer_class = serializers.RootSerializer

    def get(self, request, format=None):
        """API Entrypoint; info about versions"""
        return Response({
            "_links": {
                "v1": reverse('api-v1-root', request=request, format=format),
            },
            "timezone": settings.TIME_ZONE,
            "version": settings.TABBYCAT_VERSION,
            "version_name": settings.TABBYCAT_CODENAME,
        })


@extend_schema(tags=['root'], summary="API v1 root")
class APIV1RootView(GenericAPIView):
    permission_classes = [AllowAny]
    name = "API Version 1 Root"
    serializer_class = serializers.V1RootSerializer
    lookup_field = 'slug'
    lookup_url_kwarg = 'tournament_slug'

    def get(self, request, format=None):
        """Entrypoint for version 1 of the API"""
        tournaments_create_url = reverse('api-tournament-list', request=request, format=format)
        institution_create_url = reverse('api-global-institution-list', request=request, format=format)
        users_create_url = reverse('api-user-list', request=request, format=format)
        return Response({
            "_links": {
                "tournaments": tournaments_create_url,
                "institutions": institution_create_url,
                "users": users_create_url,
            },
        })


@extend_schema(tags=['tournaments'])
@extend_schema_view(
    list=extend_schema(summary="List tournaments"),
    create=extend_schema(summary="Create tournament"),
    retrieve=extend_schema(summary="Get tournament", parameters=[tournament_parameter]),
    update=extend_schema(summary="Change tournament", parameters=[tournament_parameter]),
    partial_update=extend_schema(summary="Patch tournament", parameters=[tournament_parameter]),
    destroy=extend_schema(summary="Delete tournament", parameters=[tournament_parameter]),
)
class TournamentViewSet(APILogActionMixin, ModelViewSet):
    permission_classes = [IsAdminOrReadOnly]
    # Don't use TournamentAPIMixin here, it's not filtering objects by tournament.
    queryset = Tournament.objects.all().prefetch_related(
        'breakcategory_set',
        Prefetch('round_set',
            queryset=Round.objects.filter(completed=False).annotate(Count('debate')).order_by('seq'),
            to_attr='current_round_set'),
    )
    serializer_class = serializers.TournamentSerializer
    lookup_field = 'slug'
    lookup_url_kwarg = 'tournament_slug'
    action_log_type_created = ActionLogEntry.ActionType.TOURNAMENT_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.TOURNAMENT_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.TOURNAMENT_DELETE


@extend_schema(tags=['tournaments'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament preferences"),
    retrieve=extend_schema(summary="Get tournament preference"),
    update=extend_schema(summary="Modify tournament preference"),
    partial_update=extend_schema(summary="Patch tournament preference"),
    bulk=extend_schema(summary="Update multiple tournament preferences"),
)
class TournamentPreferenceViewSet(TournamentFromUrlMixin, PublicAPIMixin, APILogActionMixin, PerInstancePreferenceViewSet):
    """
    """
    # Blank comment to avoid comment from TournamentFromUrlMixin appearing.
    queryset = TournamentPreferenceModel.objects.all()
    serializer_class = PreferenceSerializer

    list_permission = Permission.VIEW_SETTINGS
    update_permission = Permission.EDIT_SETTINGS

    action_log_content_object_attr = 'obj'
    action_log_type_updated = ActionLogEntry.ActionType.OPTIONS_EDIT

    def get_related_instance(self):
        return self.tournament

    def get_queryset(self):
        qs = super().get_queryset()
        if not user_has_permission(self.request.user, self.list_permission, self.tournament):
            return [pref for pref in qs if not getattr(pref.preference, 'sensitive', False)]
        return qs


@extend_schema(tags=['rounds'])
@extend_schema_view(
    list=extend_schema(summary="List rounds of a tournament", parameters=[tournament_parameter]),
    create=extend_schema(summary="Create round", parameters=[tournament_parameter]),
    retrieve=extend_schema(summary="Get round", parameters=round_parameters),
    update=extend_schema(summary="Update round", parameters=round_parameters),
    partial_update=extend_schema(summary="Patch round", parameters=round_parameters),
    destroy=extend_schema(summary="Delete round", parameters=round_parameters),
)
class RoundViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.RoundSerializer
    lookup_field = 'seq'
    lookup_url_kwarg = 'round_seq'
    action_log_type_created = ActionLogEntry.ActionType.ROUND_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.ROUND_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.ROUND_DELETE

    create_permission = Permission.CREATE_ROUND
    update_permission = Permission.EDIT_ROUND
    destroy_permission = False

    def get_queryset(self):
        return super().get_queryset().select_related(
            'break_category', 'break_category__tournament',
        ).prefetch_related('roundmotion_set', 'roundmotion_set__motion', 'roundmotion_set__motion__tournament')


@extend_schema(tags=['motions'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament motions"),
    create=extend_schema(summary="Create motion"),
    retrieve=extend_schema(summary="Get motion", parameters=[id_parameter]),
    update=extend_schema(summary="Update motion", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch motion", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete motion", parameters=[id_parameter]),
)
class MotionViewSet(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    serializer_class = serializers.MotionSerializer
    access_preference = ('public_motions', 'motion_tab_released')
    access_operator = any
    action_log_type_created = ActionLogEntry.ActionType.MOTION_EDIT
    action_log_type_updated = ActionLogEntry.ActionType.MOTION_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.MOTION_DELETE

    list_permission = Permission.VIEW_MOTION
    create_permission = Permission.EDIT_MOTION
    update_permission = Permission.EDIT_MOTION
    destroy_permission = False

    def get_queryset(self):
        filters = Q()
        if self.tournament.pref('public_motions') and not (self.tournament.pref('motion_tab_released') or self.request.user.is_staff):
            filters &= Q(rounds__motions_status=Round.MotionsStatus.MOTIONS_RELEASED)
        return super().get_queryset().filter(filters).prefetch_related('roundmotion_set', 'roundmotion_set__round')


@extend_schema(tags=['break-categories'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament break categories"),
    create=extend_schema(summary="Create break category"),
    retrieve=extend_schema(summary="Get break category", parameters=[id_parameter]),
    update=extend_schema(summary="Update break category", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch break category", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete break category", parameters=[id_parameter]),
)
class BreakCategoryViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.BreakCategorySerializer
    action_log_type_created = ActionLogEntry.ActionType.BREAK_CATEGORIES_EDIT
    action_log_type_updated = ActionLogEntry.ActionType.BREAK_CATEGORIES_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.BREAK_CATEGORY_DELETE

    list_permission = Permission.VIEW_BREAK_CATEGORIES
    create_permission = Permission.EDIT_BREAK_CATEGORIES
    update_permission = Permission.EDIT_BREAK_CATEGORIES
    destroy_permission = Permission.EDIT_BREAK_CATEGORIES


@extend_schema(tags=['speaker-categories'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament speaker categories"),
    create=extend_schema(summary="Create speaker category"),
    retrieve=extend_schema(summary="Get speaker category", parameters=[id_parameter]),
    update=extend_schema(summary="Update speaker category", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch speaker category", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete speaker category", parameters=[id_parameter]),
)
class SpeakerCategoryViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.SpeakerCategorySerializer
    action_log_type_created = ActionLogEntry.ActionType.SPEAKER_CATEGORIES_EDIT
    action_log_type_updated = ActionLogEntry.ActionType.SPEAKER_CATEGORIES_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.SPEAKER_CATEGORY_DELETE

    list_permission = Permission.VIEW_SPEAKER_CATEGORIES
    create_permission = Permission.EDIT_SPEAKER_CATEGORIES
    update_permission = Permission.EDIT_SPEAKER_CATEGORIES
    destroy_permission = Permission.EDIT_SPEAKER_CATEGORIES

    def get_queryset(self):
        if not self.request.user or not self.request.user.is_staff:
            return super().get_queryset().filter(public=True)
        return super().get_queryset()


@extend_schema(tags=['break-categories'], parameters=[tournament_parameter, id_parameter])
@extend_schema_view(
    get=extend_schema(summary="Get break-eligible teams for category"),
    put=extend_schema(summary="Update break eligibility of teams"),
    patch=extend_schema(summary="Add teams as break-eligible"),
)
class BreakEligibilityView(TournamentAPIMixin, TournamentPublicAPIMixin, RetrieveUpdateAPIView):
    serializer_class = serializers.BreakEligibilitySerializer
    access_preference = 'public_break_categories'
    action_log_type_updated = ActionLogEntry.ActionType.BREAK_ELIGIBILITY_EDIT

    list_permission = Permission.VIEW_BREAK_ELIGIBILITY
    create_permission = Permission.EDIT_BREAK_ELIGIBILITY
    update_permission = Permission.EDIT_BREAK_ELIGIBILITY

    def get_queryset(self):
        return super().get_queryset().prefetch_related('team_set')


@extend_schema(tags=['speaker-categories'], parameters=[tournament_parameter, id_parameter])
@extend_schema_view(
    get=extend_schema(summary="Get speaker category membership"),
    put=extend_schema(summary="Update membership of speaker category"),
    patch=extend_schema(summary="Add speakers to category"),
)
class SpeakerEligibilityView(TournamentAPIMixin, TournamentPublicAPIMixin, RetrieveUpdateAPIView):
    serializer_class = serializers.SpeakerEligibilitySerializer
    access_preference = 'public_participants'
    action_log_type_updated = ActionLogEntry.ActionType.SPEAKER_ELIGIBILITY_EDIT

    list_permission = Permission.VIEW_SPEAKER_ELIGIBILITY
    create_permission = Permission.EDIT_SPEAKER_ELIGIBILITY
    update_permission = Permission.EDIT_SPEAKER_ELIGIBILITY

    def get_queryset(self):
        qs = super().get_queryset().prefetch_related('speaker_set')
        if not self.request.user or not self.request.user.is_staff:
            return qs.filter(public=True)
        return qs


@extend_schema(tags=['break-categories'], parameters=[tournament_parameter, id_parameter])
@extend_schema_view(list=extend_schema(summary="Get breaking teams"))
class BreakingTeamsView(TournamentAPIMixin, TournamentPublicAPIMixin, GenerateBreakMixin, GenericViewSet, ListModelMixin):
    serializer_class = serializers.BreakingTeamSerializer
    tournament_field = 'break_category__tournament'
    pagination_class = None
    access_preference = 'public_breaking_teams'
    action_log_content_object_attr = 'break_category'

    list_permission = Permission.VIEW_BREAK
    create_permission = Permission.GENERATE_BREAK
    update_permission = Permission.GENERATE_BREAK
    destroy_permission = Permission.GENERATE_BREAK

    @property
    def break_category(self):
        if not hasattr(self, "_break_category"):
            self._break_category = get_object_or_404(BreakCategory, tournament=self.tournament, pk=self.kwargs.get('pk'))
        return self._break_category

    def get_queryset(self):
        return super().get_queryset().filter(
            break_category=self.break_category).select_related('team', 'team__tournament').order_by('rank')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['break_category'] = self.break_category
        return context

    @extend_schema(summary="Generate break")
    def create(self, request, *args, **kwargs):
        self.generate_break((self.break_category,))
        self.log_action(type=ActionLogEntry.ActionType.BREAK_GENERATE_ONE, agent=ActionLogEntry.Agent.API)
        return self.list(request, *args, **kwargs)

    @extend_schema(summary="Delete break")
    def destroy(self, request, *args, **kwargs):
        """
        Destroy is normally for a specific instance, now QuerySet.
        """
        self.filter_queryset(self.get_queryset()).delete()
        self.log_action(type=ActionLogEntry.ActionType.BREAK_DELETE, agent=ActionLogEntry.Agent.API)
        return Response(status=204)  # No content

    @extend_schema(summary="Update remark and regenerate break")
    def update(self, request, *args, **kwargs):
        serializer = serializers.PartialBreakingTeamSerializer(data=self.request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        self.obj = serializer.save()
        self.log_action(type=ActionLogEntry.ActionType.BREAK_UPDATE_ONE, agent=ActionLogEntry.Agent.API)

        return self.create(request, *args, **kwargs)


@extend_schema(tags=['institutions'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List institutions in tournament", parameters=[
        OpenApiParameter('region', description='Only include institutions from the region', required=False, type=str),
    ]),
)
class InstitutionViewSet(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    serializer_class = serializers.PerTournamentInstitutionSerializer
    access_preference = 'public_institutions_list'
    action_log_type_created = ActionLogEntry.ActionType.INSTITUTION_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.INSTITUTION_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.INSTITUTION_DELETE

    list_permission = Permission.VIEW_INSTITUTIONS
    create_permission = Permission.ADD_INSTITUTIONS
    update_permission = Permission.ADD_INSTITUTIONS
    destroy_permission = Permission.ADD_INSTITUTIONS

    def perform_create(self, serializer):
        self.obj = serializer.save()
        self.log_action(type=self.action_log_type_created, agent=ActionLogEntry.Agent.API)

    def get_queryset(self):
        params = InstitutionParamsSerializer(data=self.request.query_params)
        params.is_valid(raise_exception=True)

        filters = Q()
        if region := params.validated_data.get('region'):
            filters &= Q(region__name=region.name)

        qs = Institution.objects.filter(
            Q(adjudicator__tournament=self.tournament) | Q(team__tournament=self.tournament),
            filters,
        ).distinct().select_related('region').prefetch_related(
            Prefetch('team_set', queryset=self.tournament.team_set.all()),
            Prefetch('adjudicator_set', queryset=self.tournament.adjudicator_set.all()),
            Prefetch('tournamentinstitution_set',
                queryset=self.tournament.tournamentinstitution_set.all().prefetch_related(
                    'coach_set__answers__question__tournament', 'answers__question__tournament')),
            Prefetch('venue_constraints', queryset=VenueConstraint.objects.filter(
                category__tournament=self.tournament,
            ).select_related('category__tournament')),
        )
        for inst in qs:
            inst.tournament = t[0] if len(t := inst.tournamentinstitution_set.all()) == 1 else None
        return qs


@extend_schema(tags=['teams'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List teams in tournament"),
    create=extend_schema(summary="Create team"),
    retrieve=extend_schema(summary="Get team", parameters=[id_parameter]),
    update=extend_schema(summary="Update team", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch team", parameters=[id_parameter], description=participant_patch_description),
    destroy=extend_schema(summary="Delete team", parameters=[id_parameter]),
)
class TeamViewSet(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    schema = RelationshipUpdateSchema()
    serializer_class = serializers.TeamSerializer
    access_preference = 'public_participants'
    action_log_type_created = ActionLogEntry.ActionType.TEAM_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.TEAM_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.TEAM_DELETE

    list_permission = Permission.VIEW_TEAMS
    create_permission = Permission.ADD_TEAMS
    update_permission = Permission.ADD_TEAMS
    destroy_permission = Permission.ADD_TEAMS

    def get_queryset(self):
        category_prefetch = Prefetch('categories', queryset=SpeakerCategory.objects.all().select_related('tournament'))
        if not self.request.user or not self.request.user.is_staff:
            category_prefetch.queryset = category_prefetch.queryset.filter(public=True)

        base_qs = super().get_queryset()
        if self.request.user.is_staff:
            base_qs = self.model.objects.all_with_unconfirmed.filter(**self.lookup_kwargs())

        return base_qs.select_related('tournament').prefetch_related(
            Prefetch(
                'speaker_set',
                queryset=Speaker.objects.all().prefetch_related('answers__question__tournament', category_prefetch).select_related('team__tournament', 'checkin_identifier'),
            ),
            'answers__question__tournament',
            'institution_conflicts', 'venue_constraints__category__tournament',
            'break_categories', 'break_categories__tournament',
        )


@extend_schema(tags=['adjudicators'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="Get adjudicators in tournament", parameters=[
        OpenApiParameter('break', description='Only include breaking adjudicators', required=False, type=bool, default=False),
    ]),
    create=extend_schema(summary="Create adjudicator"),
    retrieve=extend_schema(summary="Get adjudicator", parameters=[id_parameter]),
    update=extend_schema(summary="Update adjudicator", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch adjudicator", parameters=[id_parameter], description=participant_patch_description),
    destroy=extend_schema(summary="Delete adjudicator", parameters=[id_parameter]),
)
class AdjudicatorViewSet(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    schema = RelationshipUpdateSchema()
    serializer_class = serializers.AdjudicatorSerializer
    access_preference = 'public_participants'
    action_log_type_created = ActionLogEntry.ActionType.ADJUDICATOR_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.ADJUDICATOR_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.ADJUDICATOR_DELETE

    list_permission = Permission.VIEW_ADJUDICATORS
    create_permission = Permission.ADD_ADJUDICATORS
    update_permission = Permission.ADD_ADJUDICATORS
    destroy_permission = Permission.ADD_ADJUDICATORS

    def get_break_permission(self):
        return self.request.user.is_staff or self.tournament.pref('public_breaking_adjs')

    def get_queryset(self):
        params = AdjudicatorParamsSerializer(data=self.request.query_params)
        params.is_valid(raise_exception=True)

        base_qs = super().get_queryset()
        if self.request.user.is_staff:
            base_qs = self.model.objects.all_with_unconfirmed.filter(**self.lookup_kwargs())

        filters = Q()
        if (breaking := params.validated_data.get('break')) and self.get_break_permission():
            filters &= Q(breaking=breaking)

        return base_qs.select_related('checkin_identifier').prefetch_related(
            'team_conflicts', 'team_conflicts__tournament',
            'adjudicator_conflicts', 'adjudicator_conflicts__tournament',
            'institution_conflicts', 'venue_constraints__category__tournament',
            'answers__question__tournament',
        ).filter(filters)


@extend_schema(tags=['institutions'])
@extend_schema_view(
    list=extend_schema(summary="List all institutions", parameters=[
        OpenApiParameter('region', description='Only include institutions from the region', required=False, type=str),
    ]),
    create=extend_schema(summary="Create institution"),
    retrieve=extend_schema(summary="Get institution", parameters=[id_parameter]),
    update=extend_schema(summary="Update institution", parameters=[id_parameter]),
    partial_update=extend_schema(
        summary="Patch institution", parameters=[id_parameter],
        description="Remove venue constraints using venue category URLs from any tournament.",
    ),
    destroy=extend_schema(summary="Delete institution", parameters=[id_parameter]),
)
class GlobalInstitutionViewSet(ModelViewSet):
    schema = RelationshipUpdateSchema()
    permission_classes = [IsAdminUser]
    serializer_class = serializers.InstitutionSerializer
    action_log_type_created = ActionLogEntry.ActionType.INSTITUTION_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.INSTITUTION_EDIT

    def get_queryset(self):
        params = InstitutionParamsSerializer(data=self.request.query_params)
        params.is_valid(raise_exception=True)

        filters = Q()
        if region := params.validated_data.get('region'):
            filters &= Q(region__name=region.name)
        return Institution.objects.filter(filters).select_related('region')


@extend_schema(tags=['teams'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List speakers in tournament"),
    create=extend_schema(summary="Add speaker"),
    retrieve=extend_schema(summary="Get speaker", parameters=[id_parameter]),
    update=extend_schema(summary="Update speaker", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch speaker", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete speaker", parameters=[id_parameter]),
)
class SpeakerViewSet(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    serializer_class = serializers.SpeakerSerializer
    tournament_field = "team__tournament"
    access_preference = 'public_participants'
    action_log_type_created = ActionLogEntry.ActionType.SPEAKER_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.SPEAKER_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.SPEAKER_DELETE

    list_permission = Permission.VIEW_TEAMS
    create_permission = Permission.ADD_TEAMS
    update_permission = Permission.ADD_TEAMS
    destroy_permission = Permission.ADD_TEAMS

    def perform_create(self, serializer):
        self.obj = serializer.save()
        self.log_action(type=self.action_log_type_created, agent=ActionLogEntry.Agent.API)

    def get_queryset(self):
        category_prefetch = Prefetch('categories', queryset=SpeakerCategory.objects.all().select_related('tournament'))

        if not self.request.user or not self.request.user.is_staff:
            category_prefetch.queryset = category_prefetch.queryset.filter(public=True)

        return super().get_queryset().select_related('checkin_identifier').prefetch_related('answers__question__tournament', category_prefetch)


@extend_schema(tags=['venues'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List rooms in tournament"),
    create=extend_schema(summary="Create room"),
    retrieve=extend_schema(summary="Get room", parameters=[id_parameter]),
    update=extend_schema(summary="Update room", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch room", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete room", parameters=[id_parameter]),
)
class VenueViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.VenueSerializer
    action_log_type_created = ActionLogEntry.ActionType.VENUE_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.VENUE_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.VENUE_DELETE

    list_permission = Permission.VIEW_ROOMS
    create_permission = Permission.ADD_ROOMS
    update_permission = Permission.ADD_ROOMS
    destroy_permission = Permission.ADD_ROOMS

    def get_queryset(self):
        # Tournament must exist for URLs
        return super().get_queryset().select_related('tournament').prefetch_related(
            Prefetch('venuecategory_set', queryset=VenueCategory.objects.select_related('tournament').filter(tournament__isnull=False)))


@extend_schema(tags=['venues'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament venue categories"),
    create=extend_schema(summary="Create venue category"),
    retrieve=extend_schema(summary="Get venue category", parameters=[id_parameter]),
    update=extend_schema(summary="Update venue category", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch venue category", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete venue category", parameters=[id_parameter]),
)
class VenueCategoryViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.VenueCategorySerializer
    action_log_type_created = ActionLogEntry.ActionType.VENUE_CATEGORY_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.VENUE_CATEGORIES_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.VENUE_CATEGORY_DELETE

    list_permission = Permission.VIEW_ROOMCATEGORIES
    create_permission = Permission.EDIT_ROOMCATEGORIES
    update_permission = Permission.EDIT_ROOMCATEGORIES
    destroy_permission = Permission.EDIT_ROOMCATEGORIES

    def get_queryset(self):
        # Tournament must exist for URLs
        return super().get_queryset().select_related('tournament').prefetch_related(
            Prefetch('venues', queryset=Venue.objects.select_related('tournament').filter(tournament__isnull=False)))


@extend_schema(tags=['schedule'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament schedule events"),
    create=extend_schema(summary="Create schedule event"),
    retrieve=extend_schema(summary="Get schedule event", parameters=[id_parameter]),
    update=extend_schema(summary="Update schedule event", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch schedule event", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete schedule event", parameters=[id_parameter]),
)
class ScheduleEventViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.ScheduleEventSerializer
    action_log_type_created = ActionLogEntry.ActionType.SCHEDULE_EVENT_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.SCHEDULE_EVENT_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.SCHEDULE_EVENT_DELETE

    list_permission = Permission.VIEW_EVENTS
    create_permission = Permission.EDIT_EVENTS
    update_permission = Permission.EDIT_EVENTS
    destroy_permission = Permission.EDIT_EVENTS

    def get_queryset(self):
        return super().get_queryset().select_related('tournament', 'round').order_by('start_time')


@extend_schema(tags=['action-log'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List action log entries of the tournament", parameters=[ActionLogParamsSerializer]),
    retrieve=extend_schema(summary="Get action log entry", parameters=[id_parameter]),
)
class ActionLogEntryViewSet(TournamentAPIMixin, ReadOnlyModelViewSet):
    """The object link can be null after deletion. The content_type (app.model),
    object_id and object_repr identify the logged object at the time of the action.
    Names follow current tournament anonymity settings, including historical snapshots.
    Resource permissions grant full entries. The action log permission also
    grants restricted summaries (id, type, timestamp, user and agent only).
    Round and content type filters exclude restricted summaries.
    Older entries may have no snapshot or change_data.

    Version 1 of change_data contains field names only, never old or new values.
    Admin inline counts use added and deleted. Optional related_objects list
    content_type, object_id and object_repr. Formset count is the number of items.

    For formsets, change_data.items contains the operation (created, updated or
    deleted), content_type, object_id and object_repr for each affected row.
    Created and updated rows also include changed_fields.
    """

    serializer_class = serializers.ActionLogEntrySerializer

    permission_classes = [PerTournamentPermissionRequired]
    list_permission = True

    def get_queryset(self):
        # The URLs of affected debates, ballots and panels include their round
        return visible_actions(self.request.user, self.tournament).select_related(
            'tournament', 'round__tournament', 'content_type',
        ).prefetch_related(
            GenericPrefetch('content_object', [
                BallotSubmission.objects.select_related('debate__round'),
                Debate.objects.select_related('round'),
                PreformedPanel.objects.select_related('round'),
            ]),
        )

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        if self.action != 'list':
            return queryset

        params = ActionLogParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params.is_valid(raise_exception=True)
        data = params.validated_data
        filters = {key: data[key] for key in ('type', 'agent', 'user', 'round') if key in data}
        if 'round' in data or 'content_type' in data:
            queryset = queryset.filter(pk__in=visible_actions(self.request.user).values('pk'))
        if 'content_type' in data:
            filters['content_type__app_label'], filters['content_type__model'] = data['content_type'].split('.')
        if 'since' in data:
            filters['timestamp__gte'] = data['since']
        if 'until' in data:
            filters['timestamp__lt'] = data['until']
        ordering = data['ordering']
        return queryset.filter(**filters).order_by(ordering, '-id' if ordering == '-timestamp' else 'id')


@extend_schema(tags=['checkins'], parameters=[tournament_parameter, id_parameter])
class BaseCheckinsView(AdministratorAPIMixin, TournamentAPIMixin, APIView):
    name = "Check-ins"

    lookup_field = 'pk'
    lookup_url_kwarg = None

    list_permission = Permission.VIEW_CHECKIN
    create_permission = Permission.EDIT_PARTICIPANT_CHECKIN
    update_permission = Permission.EDIT_PARTICIPANT_CHECKIN
    destroy_permission = Permission.EDIT_PARTICIPANT_CHECKIN

    def get_object_queryset(self):
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        filter_kwargs = {self.lookup_field: self.kwargs[lookup_url_kwarg]}
        return self.get_queryset().filter(**filter_kwargs)

    def get_object(self):
        obj = get_object_or_404(self.get_object_queryset())

        # May raise a permission denied
        self.check_object_permissions(self.request, obj)

        if not hasattr(obj, 'checkin_identifier'):
            raise NotFound(detail='No identifier. Use POST to generate.')
        return obj

    def broadcast_checkin(self, obj, check):
        # Send result to websocket for treatment when opened; but perform the action here
        checkin = None
        if check:
            checkin = Event.objects.create(identifier=obj.checkin_identifier,
                                           tournament=self.tournament)
            checkin_dict = checkin.serialize()
            checkin_dict['owner_name'] = obj.matchup if isinstance(obj, Debate) else obj.name
        else:
            checkins = get_unexpired_checkins(self.tournament, self.window_preference_pref)
            checkins.filter(identifier=obj.checkin_identifier).delete()
            checkin_dict = {'identifier': obj.checkin_identifier.barcode}

        group_name = CheckInEventConsumer.group_prefix + "_" + self.tournament.slug
        group_send_on_commit(group_name, {
            'type': 'send_json',
            'checkins': [checkin_dict],
            'created': check,
        })
        return checkin

    def get_object_kwargs(self, obj):
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        return {lookup_url_kwarg: obj.pk}

    def get_response_dict(self, request, obj, checked, event, **kwargs):
        return {
            'object': reverse(
                self.object_api_view,
                kwargs={'tournament_slug': self.tournament.slug, **self.get_object_kwargs(obj)},
                request=request,
                format=kwargs.get('format'),
            ),
            'barcode': obj.checkin_identifier.barcode,
            'checked': checked,
            'timestamp': DateTimeField().to_representation(event.time) if event is not None else None,
        }

    def get_queryset(self):
        return self.model.objects.filter(**self.lookup_kwargs()).select_related(self.tournament_field)

    @extend_schema(request=None, responses=serializers.CheckinSerializer)
    def get(self, request, *args, **kwargs):
        """Get checkin status"""
        obj = self.get_object()

        event = get_unexpired_checkins(self.tournament, self.window_preference_pref).filter(identifier=obj.checkin_identifier)
        return Response(self.get_response_dict(request, obj, event.exists(), event.first()))

    @extend_schema(request=None, responses={200: serializers.CheckinSerializer})
    def delete(self, request, *args, **kwargs):
        """Checks out"""
        obj = self.get_object()
        self.broadcast_checkin(obj, False)
        return Response(self.get_response_dict(request, obj, False, None))

    @extend_schema(request=None, responses=serializers.CheckinSerializer)
    def put(self, request, *args, **kwargs):
        """Checks in"""
        obj = self.get_object()
        e = self.broadcast_checkin(obj, True)
        return Response(self.get_response_dict(request, obj, True, e))

    @extend_schema(request=None, responses=serializers.CheckinSerializer)
    def patch(self, request, *args, **kwargs):
        """Toggles the check-in status"""
        obj = self.get_object()
        events = get_unexpired_checkins(self.tournament, self.window_preference_pref).filter(identifier=obj.checkin_identifier)
        check = events.exists()
        e = self.broadcast_checkin(obj, not check)
        return Response(self.get_response_dict(request, obj, not check, e))

    @extend_schema(request=None, responses=serializers.CheckinSerializer)
    def post(self, request, *args, **kwargs):
        """Creates an identifier"""
        obj = self.get_object_queryset()  # Don't .get() as create_identifiers expects a queryset
        if not obj.exists():
            raise NotFound("Object could not be found")
        status = 200 if hasattr(obj, 'checkin_identifier') else 201
        create_identifiers(self.model.checkin_identifier.related.related_model, obj)
        return Response(self.get_response_dict(request, obj.get(), False, None), status=status)


class PersonCheckinMixin:
    class CustomPermission(BasePermission):
        def has_permission(self, request, view):
            return (
                request.method != 'POST' and
                view.participant_requester is not None and
                view.tournament.pref('public_checkins_submit')
            )

    authentication_classes = [TokenAuthentication, SessionAuthentication, URLKeyAuthentication]
    permission_classes = [PerTournamentPermissionRequired | CustomPermission]

    @property
    def participant_requester(self):
        if isinstance(person := self.request.auth, Person):
            return person

    def get_queryset(self):
        p_filter = Q()
        if self.participant_requester is not None:
            p_filter &= Q(id=self.participant_requester.id)
        return super().get_queryset().filter(p_filter)


@extend_schema(tags=['adjudicators'])
@extend_schema_view(
    get=extend_schema(summary="Get adjudicator checkin status"),
    delete=extend_schema(summary="Check out adjudicator"),
    put=extend_schema(summary="Check in adjudicator"),
    patch=extend_schema(summary="Toggle adjudicator checkin status"),
    post=extend_schema(summary="Create adjudicator checkin identifier"),
)
class AdjudicatorCheckinsView(PersonCheckinMixin, BaseCheckinsView):
    model = Adjudicator
    object_api_view = 'api-adjudicator-detail'
    window_preference_pref = 'checkin_window_people'


@extend_schema(tags=['teams'])
@extend_schema_view(
    get=extend_schema(summary="Get speaker checkin status"),
    delete=extend_schema(summary="Check out speaker"),
    put=extend_schema(summary="Check in speaker"),
    patch=extend_schema(summary="Toggle speaker checkin status"),
    post=extend_schema(summary="Create speaker checkin identifier"),
)
class SpeakerCheckinsView(PersonCheckinMixin, BaseCheckinsView):
    model = Speaker
    object_api_view = 'api-speaker-detail'
    window_preference_pref = 'checkin_window_people'
    tournament_field = 'team__tournament'


@extend_schema(tags=['venues'])
@extend_schema_view(
    get=extend_schema(summary="Get room checkin status"),
    delete=extend_schema(summary="Check out room"),
    put=extend_schema(summary="Check in room"),
    patch=extend_schema(summary="Toggle room checkin status"),
    post=extend_schema(summary="Create room checkin identifier"),
)
class VenueCheckinsView(BaseCheckinsView):
    model = Venue
    object_api_view = 'api-venue-detail'
    window_preference_pref = 'checkin_window_venues'

    create_permission = Permission.EDIT_ROOM_CHECKIN
    update_permission = Permission.EDIT_ROOM_CHECKIN
    destroy_permission = Permission.EDIT_ROOM_CHECKIN


@extend_schema(tags=['debates'])
@extend_schema_view(
    get=extend_schema(summary="Get debate checkin status"),
    delete=extend_schema(summary="Check out debate"),
    put=extend_schema(summary="Check in debate"),
    patch=extend_schema(summary="Toggle debate checkin status"),
    post=extend_schema(summary="Create debate checkin identifier"),
)
class DebateCheckinsView(BaseCheckinsView):
    model = Debate
    object_api_view = 'api-pairing-detail'
    window_preference_pref = False
    tournament_field = 'round__tournament'
    lookup_url_kwarg = 'debate_pk'
    lookup_field = 'pk'

    create_permission = Permission.EDIT_DEBATE_CHECKIN
    update_permission = Permission.EDIT_DEBATE_CHECKIN
    destroy_permission = Permission.EDIT_DEBATE_CHECKIN

    def get_object_kwargs(self, obj):
        return {'debate_pk': obj.pk, 'round_seq': obj.round.seq}


def get_metrics_params(generator):
    def metric_type(ranked_only=True, for_extra=False):
        choices = generator.get_metric_choices(ranked_only=ranked_only, for_extra=for_extra)
        return {
            'type': 'array',
            'items': {'type': 'string', 'enum': [key for key, _ in choices]},
        }
    desc_default = '; default is tournament settings'
    if generator is SpeakerStandingsGenerator:
        # Score criteria are per-tournament, so their metric keys can't be
        # enumerated in a static schema.
        desc_default += ('. Score criteria also provide the metrics '
            '`criterion_avg_<seq>` and `criterion_total_<seq>`, where `<seq>` is '
            "the criterion's sequence number")
    return [
        OpenApiParameter('metrics',
            description='Rank participants with these metrics' + desc_default,
            required=False, type=metric_type(), explode=False),
        OpenApiParameter('extra_metrics',
            description='Include these unranked metrics for participants' + desc_default,
            required=False, type=metric_type(ranked_only=False, for_extra=True), explode=False),
    ]


class BaseStandingsView(TournamentAPIMixin, TournamentPublicAPIMixin, GenericAPIView):
    lookup_field = 'slug'
    lookup_url_kwarg = 'tournament_slug'

    def get_metrics(self):
        if self.params.get('metrics'):
            return self.params.get('metrics'), (self.params.get('extra_metrics') or [])

        pref_model = self.model.__name__.lower()
        return self.tournament.pref(pref_model + '_standings_precedence'), self.tournament.pref(pref_model + '_standings_extra_metrics')

    def get_queryset(self):
        return self.model.objects.filter(**{self.tournament_field: self.tournament}).select_related(self.tournament_field)

    def get_max_round(self):
        if self.params.get('round'):
            return self.params.get('round')
        round = Round.objects.filter(tournament=self.tournament, stage=Round.Stage.PRELIMINARY, completed=True).order_by('seq').last()
        if round is None:
            raise ValidationError({'round': 'No completed preliminary rounds. Specify a round explicitly.'})
        return round

    @property
    def generator_kwargs(self):
        return {}

    @extend_schema(tags=['standings'], parameters=[
        tournament_parameter,
        OpenApiParameter('category', description='Only include participants in a category (ID)', required=False, type=int),
        OpenApiParameter('round', description='Sequence of last round to take into account. Defaults to the last completed preliminary round; required if none exist.', required=False, type=int),
    ])
    def get(self, request, **kwargs):
        """Get current standings"""
        params_serializer = StandingsParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params_serializer.is_valid(raise_exception=True)
        self.params = params_serializer.validated_data

        queryset = self.get_queryset()
        metrics, extra_metrics = self.get_metrics()
        try:
            generator = self.generator(metrics, ('rank',), extra_metrics, **self.generator_kwargs)
            standings = generator.generate(queryset, round=self.get_max_round())
        except StandingsError as e:
            raise ValidationError({'detail': str(e)}) from e
        serializer = self.get_serializer(iter(standings), many=True)
        return Response(serializer.data)


@extend_schema_view(
    get=extend_schema(
        summary="Get substantive speaker standings",
        parameters=get_metrics_params(SpeakerStandingsGenerator),
        responses=serializers.SpeakerStandingsSerializer(many=True),
    ),
)
class SubstantiveSpeakerStandingsView(BaseStandingsView):
    name = "Speaker Standings"
    serializer_class = serializers.SpeakerStandingsSerializer
    access_preference = 'speaker_tab_released'
    model = Speaker
    tournament_field = 'team__tournament'

    generator = SpeakerStandingsGenerator
    missable_preference = 'standings_missed_debates'
    missable_field = 'count'

    list_permission = Permission.VIEW_SPEAKERSSTANDINGS

    def get_queryset(self):
        params_serializer = SpeakerStandingsParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params_serializer.is_valid(raise_exception=True)
        self.params |= params_serializer.validated_data

        if category := self.params.get('category', None):
            return super().get_queryset().filter(categories__pk=category.id)
        return super().get_queryset()

    @property
    def generator_kwargs(self):
        # Needed for the generator to build this tournament's score criterion metrics.
        kwargs = {'tournament': self.tournament}
        missable = -1 if self.missable_preference is None else self.tournament.pref(self.missable_preference)
        if missable < 0:
            return kwargs
        total_prelim_rounds = self.tournament.round_set.filter(
            stage=Round.Stage.PRELIMINARY).count()
        kwargs['rank_filter'] = (self.missable_field, total_prelim_rounds - missable)
        return kwargs

    def get_metrics(self):
        metrics, extra_metrics = super().get_metrics()

        if self.tournament.pref(self.missable_preference) >= 0 and self.missable_field not in metrics and self.missable_field not in extra_metrics:
            extra_metrics.append(self.missable_field)
        return metrics, extra_metrics


@extend_schema_view(
    get=extend_schema(summary="Get reply speaker standings", responses=serializers.SpeakerStandingsSerializer(many=True)),
)
class ReplySpeakerStandingsView(SubstantiveSpeakerStandingsView):
    missable_preference = 'standings_missed_replies'
    missable_field = 'replies_count'

    def get_metrics(self):
        return ('replies_avg',), ('replies_stddev', 'replies_count')


@extend_schema_view(
    get=extend_schema(
        summary="Get team standings",
        parameters=get_metrics_params(TeamStandingsGenerator),
        responses=serializers.TeamStandingsSerializer(many=True),
    ),
)
class TeamStandingsView(BaseStandingsView):
    name = 'Team Standings'
    serializer_class = serializers.TeamStandingsSerializer
    access_preference = 'team_tab_released'
    model = Team
    generator = TeamStandingsGenerator

    list_permission = Permission.VIEW_TEAMSTANDINGS

    def get_queryset(self):
        params_serializer = TeamStandingsParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params_serializer.is_valid(raise_exception=True)
        self.params |= params_serializer.validated_data

        if category := self.params.get('category', None):
            return super().get_queryset().filter(break_categories__pk=category.id)
        return super().get_queryset()


@extend_schema(tags=['standings'], parameters=[tournament_parameter])
@extend_schema_view(
    get=extend_schema(
        summary="Get adjudicator standings",
        responses=serializers.AdjudicatorStandingsSerializer(many=True),
    ),
)
class AdjudicatorStandingsView(TournamentAPIMixin, TournamentPublicAPIMixin, ListAPIView):
    """List adjudicator standings (base score, final weighted score, per-round scores). Public field visibility is conditioned on adjudicators_tab_released and adjudicators_tab_shows."""
    serializer_class = serializers.AdjudicatorStandingsSerializer
    access_preference = 'adjudicators_tab_released'
    list_permission = Permission.VIEW_FEEDBACK_OVERVIEW

    def get_queryset(self):
        feedback_weight = self.tournament.current_round.feedback_weight
        adjs = self.tournament.adjudicator_set.select_related('tournament').prefetch_related(
            'debateadjudicator_set__debate__round__tournament',
        ).all()
        feedback_scores = dict(
            AdjudicatorFeedback.objects.filter(
                adjudicator__in=adjs, confirmed=True, ignored=False,
            ).exclude(source_adjudicator__type=DebateAdjudicator.TYPE_TRAINEE).values('adjudicator_id').annotate(avg=Avg('score')),
        )
        round_feedback = {
            (fb['adjudicator_id'], fb['round_id']): fb['avg_score']
            for fb in AdjudicatorFeedback.objects.filter(
                adjudicator__in=adjs, confirmed=True, ignored=False,
            ).exclude(source_adjudicator__type=DebateAdjudicator.TYPE_TRAINEE).annotate(
                round_id=Coalesce("source_adjudicator__debate__round_id", "source_team__debate__round_id"),
            ).values('adjudicator_id', 'round_id').annotate(avg_score=Avg('score'))
        }
        for adj in adjs:
            adj.final_score = adj.base_score * (1 - feedback_weight) + (feedback_weight * feedback_scores.get(adj.pk, 0))
            for d_adj in adj.debateadjudicator_set.all():
                d_adj.score = round_feedback.get((adj.pk, d_adj.debate.round_id))
        return adjs


@extend_schema(tags=['standings'], parameters=[
    tournament_parameter,
    OpenApiParameter('replies', description='Whether to include reply speeches', required=False, type=bool, default=False),
    OpenApiParameter('substantive', description='Whether to include substantive speeches', required=False, type=bool, default=True),
    OpenApiParameter('ghost', description='Include ghost (iron-person) scores', required=False, type=bool, default=False),
])
@extend_schema_view(
    list=extend_schema(summary="Get speaker scores per round", responses=serializers.SpeakerRoundScoresSerializer(many=True)),
)
class SpeakerRoundStandingsRoundsView(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    serializer_class = serializers.SpeakerRoundScoresSerializer
    tournament_field = "team__tournament"
    access_preference = 'speaker_tab_released'

    list_permission = Permission.VIEW_SPEAKERSSTANDINGS

    def get_queryset(self):
        return super().get_queryset().order_by('pk')

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        speakers = page if page is not None else queryset
        data = self.get_round_scores(speakers)
        serializer = self.get_serializer(data, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def get_round_scores(self, speakers):
        data = {s.id: s for s in speakers}

        # Bulk load debateteams for all speakers' teams (avoids N+1 from per-speaker access)
        team_ids = list({s.team_id for s in data.values()})
        debateteams_by_team_id = defaultdict(list)
        debate_teams = DebateTeam.objects.filter(team_id__in=team_ids).select_related('debate__round__tournament').order_by('debate__round__seq', 'pk')
        for dt in debate_teams:
            debateteams_by_team_id[dt.team_id].append(dt)

        params_serializer = SpeakerRoundStandingsRoundsParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params_serializer.is_valid(raise_exception=True)

        # We already have the speakers, so clear the manager's default speaker join.
        speaker_scores = SpeakerScore.objects.select_related(None).select_related(
            'debate_team__debate__round__tournament', 'ballot_submission__debate__round__tournament',
        ).filter(
            ballot_submission__confirmed=True, speaker_id__in=data.keys(),
        ).order_by('speaker_id', 'debate_team_id', 'position')

        if params_serializer.validated_data.get('ghost', False):
            speaker_scores = speaker_scores.filter(ghost=True)
        if params_serializer.validated_data.get('replies', False):
            speaker_scores = speaker_scores.filter(position=self.tournament.reply_position)
        elif params_serializer.validated_data.get('substantive', True):
            speaker_scores = speaker_scores.filter(position__lte=self.tournament.last_substantive_position)

        for spk in data.values():
            spk.debateteams = [copy(dt) for dt in debateteams_by_team_id[spk.team_id]]
            for dt in spk.debateteams:
                dt.scores = []

        for speaker, all_scores in groupby(speaker_scores, key=lambda ss: ss.speaker_id):
            speaker_rounds = {dt.id: dt for dt in data[speaker].debateteams}
            speaker_rounds_by_round = {dt.debate.round_id: dt for dt in data[speaker].debateteams}
            for dt, round_scores in groupby(all_scores, key=lambda ss: ss.debate_team_id):
                round_scores = list(round_scores)
                if dt not in speaker_rounds:
                    # A speaker can be moved to another team after ballots have
                    # been submitted. Associate scores from their former team
                    # with the current team's entry for that round, if it has
                    # one, rather than returning the round twice.
                    score_debate_team = round_scores[0].debate_team
                    debate_team = speaker_rounds_by_round.get(score_debate_team.debate.round_id)
                    if debate_team is None:
                        debate_team = copy(score_debate_team)
                        debate_team.scores = []
                        data[speaker].debateteams.append(debate_team)
                        speaker_rounds_by_round[debate_team.debate.round_id] = debate_team
                    speaker_rounds[dt] = debate_team
                speaker_rounds[dt].scores.extend(round_scores)

        return list(data.values())


@extend_schema(tags=['standings'], parameters=[
    tournament_parameter,
])
@extend_schema_view(
    list=extend_schema(summary="Get team scores per round", responses=serializers.TeamRoundScoresSerializer(many=True)),
)
class TeamRoundStandingsRoundsView(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    serializer_class = serializers.TeamRoundScoresSerializer
    access_preference = 'team_tab_released'

    list_permission = Permission.VIEW_TEAMSTANDINGS

    def get_queryset(self):
        ts_pf = Prefetch('teamscore_set', queryset=TeamScore.objects.select_related('ballot_submission__debate__round__tournament').filter(ballot_submission__confirmed=True), to_attr='round_scores')
        qs = super().get_queryset().prefetch_related(
            Prefetch('debateteam_set', queryset=DebateTeam.objects.all().prefetch_related(ts_pf).select_related('debate__round__tournament')))

        for t in qs:
            for dt in t.debateteam_set.all():
                if len(dt.round_scores):
                    # There should only ever be one confirmed score
                    dt.ballot = dt.round_scores[0]
                else:
                    dt.ballot = TeamScore()

        return qs


@extend_schema(tags=['standings'], parameters=[
    tournament_parameter,
])
@extend_schema_view(
    list=extend_schema(summary="Get public team round results for current standings", responses=serializers.TeamCurrentStandingsSerializer(many=True)),
)
class TeamCurrentStandingsView(TournamentAPIMixin, TournamentPublicAPIMixin, ModelViewSet):
    """Returns per-round points/win per team, restricted to past non-silent
    preliminary rounds (respecting the ``public_team_standings`` preference).
    Speaks are excluded. Each round entry includes the team's side."""

    serializer_class = serializers.TeamCurrentStandingsSerializer
    access_preference = 'public_team_standings'

    list_permission = Permission.VIEW_TEAMSTANDINGS

    def _get_eligible_rounds(self):
        tournament = self.tournament
        if tournament.pref('all_results_released'):
            return tournament.prelim_rounds()
        return tournament.prelim_rounds(before=tournament.current_round).filter(silent=False)

    def get_queryset(self):
        ts_pf = Prefetch(
            'teamscore_set',
            queryset=TeamScore.objects.select_related(
                'ballot_submission__debate__round__tournament',
            ).filter(ballot_submission__confirmed=True),
            to_attr='round_scores',
        )
        qs = super().get_queryset().prefetch_related(
            Prefetch(
                'debateteam_set',
                queryset=DebateTeam.objects.filter(
                    debate__round__in=self._get_eligible_rounds(),
                ).prefetch_related(ts_pf).select_related('debate__round__tournament').order_by('debate__round__seq'),
            ),
        )

        for t in qs:
            for dt in t.debateteam_set.all():
                dt.ballot = dt.round_scores[0] if dt.round_scores else TeamScore()

        return qs


@extend_schema(tags=['debates'], parameters=round_parameters)
@extend_schema_view(
    list=extend_schema(summary="List pairings in round"),
    create=extend_schema(summary="Create pairing"),
    retrieve=extend_schema(summary="Get pairing", parameters=debate_parameters),
    update=extend_schema(summary="Update pairing", parameters=debate_parameters),
    partial_update=extend_schema(summary="Patch pairing", parameters=debate_parameters),
    destroy=extend_schema(summary="Delete pairing", parameters=debate_parameters),
)
class PairingViewSet(RoundAPIMixin, ModelViewSet):

    class CustomPermission(PublicPreferencePermission):
        def get_tournament_preference(self, view, op):
            t = view.tournament
            r = view.round

            draw_status = {
                'off': False,
                'current': t.current_round.id == r.id and self.get_round_status(view),
                'all-released': self.get_round_status(view),
            }[t.pref(view.access_preference)]

            result_status = t.pref('public_results') and r.completed and not r.silent
            return draw_status or result_status or t.pref('all_results_released')

        def get_round_status(self, view):
            return getattr(view.round, view.round_released_field) in view.round_released_values

    serializer_class = serializers.RoundPairingSerializer
    lookup_url_kwarg = 'debate_pk'

    access_preference = 'public_draw'

    round_released_field = 'draw_status'
    round_released_values = [Round.Status.RELEASED, Round.Status.TEAMS_RELEASED]

    list_permission = Permission.VIEW_DEBATE
    create_permission = Permission.GENERATE_DEBATE
    # update_permission = Permission.EDIT_DEBATETEAMS
    destroy_permission = Permission.DELETE_DEBATE

    permission_classes = [CustomPermission | PerTournamentPermissionRequired]

    action_log_type_created = ActionLogEntry.ActionType.DEBATE_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.DEBATE_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.DEBATE_DELETE

    def get_queryset(self):
        return super().get_queryset().select_related('round', 'round__tournament', 'venue', 'venue__tournament').prefetch_related(
            'debateteam_set', 'debateteam_set__team', 'debateteam_set__team__tournament',
            'debateadjudicator_set', 'debateadjudicator_set__adjudicator', 'debateadjudicator_set__adjudicator__tournament',
        )

    @extend_schema(summary="Delete all pairings in the round")
    def delete_all(self, request, *args, **kwargs):
        self.get_queryset().delete()
        self.obj = self.round
        self.log_action(type=ActionLogEntry.ActionType.DRAW_REGENERATE, agent=ActionLogEntry.Agent.API)
        return Response(status=204)  # No content


@extend_schema(
    tags=['debates'],
    parameters=round_parameters,
    request=serializers.DrawGenerationSerializer,
    responses={201: serializers.RoundPairingSerializer(many=True)},
    summary="Generate draw for round",
)
class GeneratePairingView(RoundAPIMixin, AdministratorAPIMixin, CreateAPIView):
    create_permission = Permission.GENERATE_DEBATE
    serializer_class = serializers.DrawGenerationSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=self.request.data)
        serializer.is_valid(raise_exception=True)

        draw = self.perform_create(serializer)
        response_serializer = serializers.RoundPairingSerializer(draw, many=True, context=self.get_serializer_context())

        headers = self.get_success_headers(serializer.data)
        return Response(response_serializer.data, status=201, headers=headers)

    def perform_create(self, serializer):
        return serializer.save()


@extend_schema(tags=['results'], parameters=debate_parameters)
@extend_schema_view(
    list=extend_schema(summary="Get debate ballots", parameters=[
        OpenApiParameter('confirmed', description='Only include confirmed ballots', required=False, type=bool, default=False),
    ]),
    create=extend_schema(summary="Create ballot"),
    retrieve=extend_schema(summary="Get ballot", parameters=[id_parameter]),
    update=extend_schema(summary="Update ballot", parameters=[id_parameter], request=serializers.UpdateBallotSerializer),
    partial_update=extend_schema(summary="Patch ballot", parameters=[id_parameter], request=serializers.UpdateBallotSerializer),
)
class BallotViewSet(RoundAPIMixin, TournamentPublicAPIMixin, ModelViewSet):

    class CustomPermission(BasePermission):
        def has_permission(self, request, view):
            return (
                (view.action in ['list', 'retrieve', 'create'] and view.tournament.pref('participant_ballots') == 'private-urls' and view.participant_requester) or
                (view.action == 'create' and view.tournament.pref('participant_ballots') == 'public') or
                (view.action in ['list', 'retrieve'] and (
                    (view.tournament.pref('private_ballots_released') and view.participant_requester is not None) or
                    view.tournament.pref('ballots_released') or
                    (view.tournament.pref('all_results_released') and view.tournament.pref('speaker_tab_released'))))
            )

    serializer_class = serializers.BallotSerializer
    access_preference = 'ballots_released'

    tournament_field = 'debate__round__tournament'
    round_field = 'debate__round'

    authentication_classes = [TokenAuthentication, SessionAuthentication, URLKeyAuthentication]
    permission_classes = [PerTournamentPermissionRequired | CustomPermission]

    list_permission = Permission.VIEW_BALLOTSUBMISSIONS
    create_permission = Permission.ADD_BALLOTSUBMISSIONS
    update_permission = Permission.EDIT_BALLOTSUBMISSIONS
    destroy_permission = Permission.MARK_BALLOTSUBMISSIONS

    action_log_type_created = ActionLogEntry.ActionType.BALLOT_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.BALLOT_EDIT

    @property
    def participant_requester(self):
        if isinstance(person := self.request.auth, Person):
            try:
                return person.adjudicator
            except Adjudicator.DoesNotExist:
                if self.action == 'create':
                    raise PermissionDenied('URL key for submitting ballot must be for an adjudicator')
                else:
                    return person.speaker.team

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['participant_requester'] = self.participant_requester
        context['debate'] = self.debate
        return context

    @property
    def debate(self):
        if hasattr(self, '_debate'):
            return self._debate

        self._debate = get_object_or_404(Debate, pk=self.kwargs.get('debate_pk'), round=self.round)
        return self._debate

    def lookup_kwargs(self):
        return {'debate': self.debate}

    def get_queryset(self):
        filters = Q()

        if isinstance(self.participant_requester, Adjudicator):
            filters &= Q(debate__debateadjudicator__adjudicator_id=self.participant_requester.id)
        if isinstance(self.participant_requester, Team):
            filters &= Q(debate__debateteam__team_id=self.participant_requester.id)

        params_serializer = BallotParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params_serializer.is_valid(raise_exception=True)

        if params_serializer.validated_data.get('confirmed') or not (getattr(self.request.user, 'is_staff', False) or self.participant_requester):
            filters &= Q(confirmed=True)
        elif params_serializer.validated_data.get('confirmed') is False:
            filters &= Q(confirmed=False)
        return super().get_queryset().filter(filters).prefetch_related(
            'debateteammotionpreference_set__motion__tournament',
            'debateteammotionpreference_set__debate_team__team__tournament',
        ).select_related(
            'motion', 'motion__tournament',
            'participant_submitter__adjudicator__tournament')

    @extend_schema(summary="Delete ballot", parameters=[id_parameter], responses={200: serializers.BallotSerializer})
    def destroy(self, request, *args, **kwargs):
        """Only mark as discarded; don't allow object deletion."""
        instance = self.get_object()
        instance.discarded = True
        instance.save()
        self.obj = instance
        self.log_action(type=ActionLogEntry.ActionType.BALLOT_DISCARD, agent=ActionLogEntry.Agent.API)
        return self.retrieve(request, *args, **kwargs)


@extend_schema(tags=['questions'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament questions"),
    create=extend_schema(summary="Create question"),
    retrieve=extend_schema(summary="Get question", parameters=[id_parameter]),
    update=extend_schema(summary="Update question", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch question", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete question", parameters=[id_parameter]),
)
class QuestionViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.QuestionSerializer
    action_log_type_created = ActionLogEntry.ActionType.QUESTION_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.QUESTION_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.QUESTION_DELETE

    list_permission = True
    create_permission = Permission.EDIT_QUESTIONS
    update_permission = Permission.EDIT_QUESTIONS
    destroy_permission = Permission.DELETE_QUESTIONS


@extend_schema(tags=['feedback'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List tournament feedback questions", parameters=[
        OpenApiParameter('from_adj', description='Only include questions given to adjudicators', required=False, type=bool, default=False),
        OpenApiParameter('from_team', description='Only include questions given to teams', required=False, type=bool, default=False),
    ]),
    create=extend_schema(summary="Create feedback question"),
    retrieve=extend_schema(summary="Get feedback question", parameters=[id_parameter]),
    update=extend_schema(summary="Update feedback question", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch feedback question", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete feedback question", parameters=[id_parameter]),
)
class FeedbackQuestionViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.FeedbackQuestionSerializer
    action_log_type_created = ActionLogEntry.ActionType.FEEDBACK_QUESTION_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.FEEDBACK_QUESTION_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.FEEDBACK_QUESTION_DELETE

    list_permission = True
    create_permission = Permission.EDIT_FEEDBACKQUESTION
    update_permission = Permission.EDIT_FEEDBACKQUESTION
    destroy_permission = Permission.EDIT_FEEDBACKQUESTION

    def get_queryset(self):
        params_serializer = FeedbackQuestionParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params_serializer.is_valid(raise_exception=True)

        filters = Q()
        if params_serializer.validated_data.get('from_adj'):
            filters &= Q(from_adj=True)
        if params_serializer.validated_data.get('from_team'):
            filters &= Q(from_team=True)
        return super().get_queryset().filter(filters)


@extend_schema(tags=['feedback'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List all tournament feedback", parameters=[
        OpenApiParameter('source_type', description='The type of participant submitter of the feedback', required=False, type=str, enum=['adjudicator', 'team']),
        OpenApiParameter('source', description='The ID of the participant submitting feedback; must be used in conjunction with `source_type`', required=False, type=int),
        OpenApiParameter('round', description='The sequence of the rounds of the submitted feedback', required=False, type={"type": "array", "items": {"type": "integer"}}, explode=False),
        OpenApiParameter('target', description='The ID of the adjudicator receiving feedback', required=False, type=int),
    ]),
    create=extend_schema(summary="Create feedback"),
    retrieve=extend_schema(summary="Get feedback", parameters=[id_parameter]),
    update=extend_schema(summary="Update feedback", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch feedback", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete feedback", parameters=[id_parameter]),
)
class FeedbackViewSet(TournamentAPIMixin, AdministratorAPIMixin, ModelViewSet):

    class CustomPermission(BasePermission):
        def has_permission(self, request, view):
            return (
                (view.action in ['list', 'retrieve', 'create'] and view.tournament.pref('participant_feedback') == 'private-urls' and view.participant_requester) or
                (view.action == 'create' and view.tournament.pref('participant_feedback') == 'public')
            )

    serializer_class = serializers.FeedbackSerializer
    tournament_field = 'adjudicator__tournament'
    action_log_type_created = ActionLogEntry.ActionType.FEEDBACK_SAVE
    action_log_type_updated = ActionLogEntry.ActionType.FEEDBACK_SAVE

    authentication_classes = [TokenAuthentication, SessionAuthentication, URLKeyAuthentication]
    permission_classes = [PerTournamentPermissionRequired | CustomPermission]

    list_permission = Permission.VIEW_FEEDBACK
    create_permission = Permission.ADD_FEEDBACK
    update_permission = Permission.EDIT_FEEDBACK_IGNORE
    destroy_permission = Permission.EDIT_FEEDBACK_CONFIRM

    @property
    def participant_requester(self):
        if isinstance(person := self.request.auth, Person):
            try:
                return person.adjudicator
            except Adjudicator.DoesNotExist:
                return person.speaker.team

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['participant_requester'] = self.participant_requester
        return context

    def perform_create(self, serializer):
        self.obj = serializer.save()
        self.log_action(type=self.action_log_type_created, agent=ActionLogEntry.Agent.API)

    def get_queryset(self):
        params = FeedbackParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params.is_valid(raise_exception=True)
        query_params = params.validated_data
        filters = Q()

        # Disallow querying for feedback that they didn't submit
        if (person := self.participant_requester) is not None:
            match type(person).__name__.lower():
                case 'adjudicator':
                    filters &= Q(source_adjudicator__adjudicator_id=person.id)
                case 'team':
                    filters &= Q(source_team__team_id=person.id)

        if query_params.get('source_type') == 'adjudicator':
            filters &= Q(source_team__isnull=True)
            if query_params.get('source'):
                filters &= Q(source_adjudicator__adjudicator_id=query_params.get('source'))
        elif query_params.get('source_type') == 'team':
            filters &= Q(source_adjudicator__isnull=True)
            if query_params.get('source'):
                filters &= Q(source_team__team_id=query_params.get('source'))
        if query_params.get('round'):
            filters &= (Q(source_adjudicator__debate__round__seq__in=query_params.get('round').split(",")) |
                Q(source_team__debate__round__seq=query_params.get('round')))
        if query_params.get('target'):
            filters &= Q(adjudicator_id=query_params.get('target'))

        return super().get_queryset().filter(filters).select_related(
            'adjudicator', 'adjudicator__tournament',
            'source_adjudicator', 'source_team', 'source_team__team',
            'source_adjudicator__adjudicator__tournament', 'source_team__team__tournament',
            'source_adjudicator__debate', 'source_team__debate',
            'source_adjudicator__debate__round', 'source_team__debate__round',
            'source_adjudicator__debate__round__tournament', 'source_team__debate__round__tournament',
            'participant_submitter__adjudicator__tournament', 'participant_submitter__speaker__team__tournament',
        ).prefetch_related('answers__question__tournament')


@extend_schema(tags=['availabilities'], parameters=round_parameters)
class AvailabilitiesViewSet(RoundAPIMixin, AdministratorAPIMixin, APIView):
    serializer_class = serializers.AvailabilitiesSerializer  # Isn't actually used
    action_log_type_updated = ActionLogEntry.ActionType.AVAIL_SAVE
    action_log_content_object_attr = None

    list_permission = Permission.VIEW_ROUNDAVAILABILITIES
    create_permission = Permission.EDIT_ROUNDAVAILABILITIES
    update_permission = Permission.EDIT_ROUNDAVAILABILITIES
    destroy_permission = Permission.EDIT_ROUNDAVAILABILITIES

    extra_params = [
        OpenApiParameter('adjudicators', description='Only include adjudicators', required=False, type=bool, default=False),
        OpenApiParameter('teams', description='Only include teams', required=False, type=bool, default=False),
        OpenApiParameter('venues', description='Only include rooms', required=False, type=bool, default=False),
    ]

    def get_field(self):
        field = ParticipantAvailabilityForeignKeyField(many=True, view_name='api-availability-list')  # Dummy view name
        field.root._context = {'request': self.request, 'tournament': self.tournament}
        return field

    def get_filters(self):
        params = AvailabilitiesParamsSerializer(data=self.request.query_params, context={'tournament': self.tournament})
        params.is_valid(raise_exception=True)

        filters = Q()
        if not params.validated_data['adjudicators']:
            filters |= Q(content_type__model='adjudicator')
        if not params.validated_data['teams']:
            filters |= Q(content_type__model='team')
        if not params.validated_data['venues']:
            filters |= Q(content_type__model='venue')
        return filters

    def get_queryset(self):
        return RoundAvailability.objects.filter(
            ~self.get_filters(), round=self.round).select_related('content_type', 'round__tournament')

    @extend_schema(summary="Get all availabilities of the round", parameters=extra_params)
    def get(self, request, *args, **kwargs):
        return Response(self.get_field().to_representation(self.get_queryset()))

    @extend_schema(summary="Toggle the availabilities of the included objects")
    def patch(self, request, *args, **kwargs):
        objs = sorted(self.get_field().to_internal_value(request.data), key=lambda o: type(o).__name__)
        for model, participants in groupby(objs, key=type):
            contenttype = ContentType.objects.get_for_model(model)

            ids = set(p.pk for p in participants)
            existing_qs = RoundAvailability.objects.filter(
                content_type=contenttype, round=self.round,
                object_id__in=ids,
            )
            existing = set(p.object_id for p in existing_qs)
            existing_qs.delete()

            RoundAvailability.objects.bulk_create(
                [RoundAvailability(content_type=contenttype, round=self.round, object_id=id) for id in ids - existing])
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)

        return self.get(request, *args, **kwargs)

    @extend_schema(summary="Mark objects as available", description="Objects already marked as available are ignored.")
    def put(self, request, *args, **kwargs):
        objs = sorted(self.get_field().to_internal_value(request.data), key=lambda o: type(o).__name__)
        for model, participants in groupby(objs, key=type):
            contenttype = ContentType.objects.get_for_model(model)
            RoundAvailability.objects.bulk_create(
                [RoundAvailability(content_type=contenttype, round=self.round, object_id=p.id) for p in participants],
                ignore_conflicts=True,
            )
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)
        return self.get(request, *args, **kwargs)

    @extend_schema(summary="Mark objects as unavailable")
    def post(self, request, *args, **kwargs):
        objs = sorted(self.get_field().to_internal_value(request.data), key=lambda o: type(o).__name__)
        for model, participants in groupby(objs, key=type):
            contenttype = ContentType.objects.get_for_model(model)
            RoundAvailability.objects.filter(
                content_type=contenttype, round=self.round,
                object_id__in=[p.id for p in participants],
            ).delete()
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)
        return self.get(request, *args, **kwargs)

    @extend_schema(summary="Delete class of availabilities", parameters=extra_params)
    def delete(self, request, *args, **kwargs):
        self.get_queryset().delete()
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)
        return Response(status=204)


@extend_schema(tags=['rounds'], parameters=round_parameters)
class SideAllocationsView(RoundAPIMixin, TournamentPublicAPIMixin, GenericAPIView):
    serializer_class = serializers.TeamSideAllocationSerializer
    pagination_class = None
    access_preference = 'public_side_allocations'
    action_log_type_updated = ActionLogEntry.ActionType.SIDE_PREALLOCATIONS_SAVE
    action_log_content_object_attr = None

    list_permission = Permission.EDIT_ALLOCATESIDES
    update_permission = Permission.EDIT_ALLOCATESIDES
    destroy_permission = Permission.EDIT_ALLOCATESIDES

    def get_queryset(self):
        return super().get_queryset().select_related('team__tournament').order_by('team_id')

    def get_validated_allocations(self):
        serializer = self.get_serializer(data=self.request.data, many=True)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    def create_allocations(self, allocations):
        TeamSideAllocation.objects.bulk_create([
            TeamSideAllocation(round=self.round, team=allocation['team'], side=allocation['side'])
            for allocation in allocations if allocation['side'] is not None
        ])

    @extend_schema(summary="Get side pre-allocations of the round",
        responses=serializers.TeamSideAllocationSerializer(many=True))
    def get(self, request, *args, **kwargs):
        serializer = self.get_serializer(self.get_queryset(), many=True)
        return Response(serializer.data)

    @extend_schema(summary="Replace all side pre-allocations of the round",
        request=serializers.TeamSideAllocationSerializer(many=True),
        responses=serializers.TeamSideAllocationSerializer(many=True))
    def put(self, request, *args, **kwargs):
        allocations = self.get_validated_allocations()
        self.get_queryset().delete()
        self.create_allocations(allocations)
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)
        return self.get(request, *args, **kwargs)

    @extend_schema(summary="Set or remove side pre-allocations of the included teams",
        request=serializers.TeamSideAllocationSerializer(many=True),
        responses=serializers.TeamSideAllocationSerializer(many=True))
    def patch(self, request, *args, **kwargs):
        allocations = self.get_validated_allocations()
        self.get_queryset().filter(team__in=[allocation['team'] for allocation in allocations]).delete()
        self.create_allocations(allocations)
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)
        return self.get(request, *args, **kwargs)

    @extend_schema(summary="Delete all side pre-allocations of the round")
    def delete(self, request, *args, **kwargs):
        self.get_queryset().delete()
        self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API)
        return Response(status=204)


@extend_schema(tags=['debates'], parameters=round_parameters)
@extend_schema_view(
    list=extend_schema(summary="List all preformed panels in the round"),
    create=extend_schema(summary="Create preformed panel"),
    retrieve=extend_schema(summary="Get preformed panel", parameters=debate_parameters),
    update=extend_schema(summary="Update preformed panel", parameters=debate_parameters),
    partial_update=extend_schema(summary="Patch preformed panel", parameters=debate_parameters),
    destroy=extend_schema(summary="Delete preformed panel", parameters=debate_parameters),
)
class PreformedPanelViewSet(RoundAPIMixin, AdministratorAPIMixin, ModelViewSet):

    serializer_class = serializers.PreformedPanelSerializer
    lookup_url_kwarg = 'debate_pk'
    action_log_type_created = ActionLogEntry.ActionType.PREFORMED_PANELS_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.PREFORMED_PANELS_ADJUDICATOR_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.PREFORMED_PANELS_DELETE

    list_permission = Permission.VIEW_PREFORMEDPANELS
    create_permission = Permission.EDIT_PREFORMEDPANELS
    update_permission = Permission.EDIT_PREFORMEDPANELS
    destroy_permission = Permission.EDIT_PREFORMEDPANELS

    def get_object(self):
        # SimpleMetadata probes PUT endpoints with get_object(). This view also
        # uses PUT for the add_blank collection action, where there is no panel
        # identifier to look up. Treat that probe as a missing object so DRF can
        # omit object metadata instead of raising an AssertionError.
        if self.lookup_url_kwarg not in self.kwargs:
            raise NotFound
        return super().get_object()

    def get_queryset(self):
        return super().get_queryset().select_related('round', 'round__tournament').prefetch_related(
            'preformedpaneladjudicator_set__adjudicator__tournament',
        )

    @extend_schema(summary="Delete all preformed panels from round")
    def delete_all(self, request, *args, **kwargs):
        self.get_queryset().delete()
        self.obj = self.round
        self.log_action(type=ActionLogEntry.ActionType.PREFORMED_PANELS_DELETE, agent=ActionLogEntry.Agent.API)
        return Response(status=204)  # No content

    @extend_schema(summary="Add blank preformed panels")
    def add_blank(self, request, *args, **kwargs):
        """Adds a complete set of panels with calculated brackets and liveness.
        Existing panels keep their adjudicators and have their brackets and liveness refreshed."""
        update_or_create_preformed_panels(self.round)
        self.obj = self.round
        self.log_action(type=self.action_log_type_created, agent=ActionLogEntry.Agent.API)

        return self.list(request, *args, **kwargs)


@extend_schema(tags=['users'])
@extend_schema_view(
    list=extend_schema(summary="List all users"),
    create=extend_schema(summary="Create user"),
    retrieve=extend_schema(summary="Get user", parameters=[id_parameter]),
    update=extend_schema(summary="Update user", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch user", parameters=[id_parameter]),
    destroy=extend_schema(summary="Deactivate user", parameters=[id_parameter]),
)
class UserViewSet(ModelViewSet):
    serializer_class = serializers.UserSerializer
    permission_classes = [IsAdminUser]

    def get_queryset(self):
        qs = get_user_model().objects.prefetch_related('membership_set__group__tournament', 'userpermission_set__tournament')
        for user in qs:
            user.tournaments = get_permissions(user)
        return qs

    def get_object(self):
        obj = super().get_object()
        obj.tournaments = get_permissions(obj)
        return obj

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save()


@extend_schema(tags=['users'])
@extend_schema_view(
    retrieve=extend_schema(summary="Get own user information", parameters=[id_parameter]),
)
class OwnUserViewSet(UserViewSet):
    serializer_class = serializers.UserSerializer

    def get_object(self):
        queryset = self.filter_queryset(self.get_queryset())
        obj = get_object_or_404(queryset, pk=self.request.user.pk)
        obj.tournaments = get_permissions(obj)
        return obj


@extend_schema(tags=['users'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List all permission groups in tournament"),
    create=extend_schema(summary="Create group"),
    retrieve=extend_schema(summary="Get group", parameters=[id_parameter]),
    update=extend_schema(summary="Update group", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch group", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete group", parameters=[id_parameter]),
)
class GroupViewSet(TournamentAPIMixin, AdministratorAPIMixin, ModelViewSet):
    serializer_class = serializers.GroupSerializer


@extend_schema(tags=['scorecriteria'], parameters=[tournament_parameter])
@extend_schema_view(
    list=extend_schema(summary="List all score criteria in tournament"),
    create=extend_schema(summary="Create score criterion"),
    retrieve=extend_schema(summary="Get score criterion", parameters=[id_parameter]),
    update=extend_schema(summary="Update score criterion", parameters=[id_parameter]),
    partial_update=extend_schema(summary="Patch score criterion", parameters=[id_parameter]),
    destroy=extend_schema(summary="Delete score criterion", parameters=[id_parameter]),
)
class ScoreCriterionViewSet(TournamentAPIMixin, PublicAPIMixin, ModelViewSet):
    serializer_class = serializers.ScoreCriterionSerializer


@extend_schema(tags=['participants'])
@extend_schema_view(
    retrieve=extend_schema(summary="Get participant from private URL key", parameters=[id_parameter]),
)
class ParticipantIdentificationView(TournamentAPIMixin, ModelViewSet):
    serializer_class = serializers.ParticipantIdentificationSerializer
    authentication_classes = [URLKeyAuthentication]

    def get_object(self):
        return self.request.auth


class ParticipantWebPushDeviceViewSet(TournamentAPIMixin, BaseWebPushDeviceViewSet):
    serializer_class = serializers.ParticipantWebPushDeviceSerializer
    authentication_classes = [URLKeyAuthentication]
