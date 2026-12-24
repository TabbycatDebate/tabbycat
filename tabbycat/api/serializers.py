from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from datetime import date, datetime, time
from functools import partial, partialmethod
from typing import Optional

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from push_notifications.api.rest_framework import WebPushDeviceSerializer
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.fields import get_error_detail, SkipField
from rest_framework.settings import api_settings

from actionlog.models import ActionLogEntry
from actionlog.privacy import display_changes, display_snapshot
from actionlog.schema import ActionChangeDataSerializer
from adjallocation.models import DebateAdjudicator, PreformedPanel
from adjfeedback.models import AdjudicatorBaseScoreHistory, AdjudicatorFeedback, AdjudicatorFeedbackQuestion
from breakqual.models import BreakCategory, BreakingTeam
from draw.generator import DrawUserError
from draw.manager import DrawManager
from draw.models import Debate, DebateTeam, TeamSideAllocation
from motions.models import DebateTeamMotionPreference, Motion, RoundMotion
from notifications.models import ParticipantWebPushDevice
from options.preferences import (BPAssignmentMethod, BPPositionCost, BPPullupDistribution, DrawAvoidConflicts,
    DrawBracketPenalty, DrawOddBracket, DrawPairingMethod, DrawPullupRestriction, DrawSideAllocations)
from participants.emoji import pick_unused_emoji
from participants.models import Adjudicator, Coach, Institution, Person, Region, Speaker, SpeakerCategory, Team
from participants.utils import populate_code_names
from privateurls.utils import populate_url_keys
from registration.models import Answer, Question
from results.confirmation import lock_debate_for_confirmation, merge_and_confirm_individual_ballots
from results.models import BallotSubmission, ScoreCriterion, SpeakerScore, Submission, TeamScore
from results.result import DebateResult, ResultError
from standings.speakers import SpeakerStandingsGenerator
from standings.teams import TeamStandingsGenerator
from tournaments.models import Round, ScheduleEvent, Tournament
from users.models import Group, Membership, UserPermission
from users.permissions import get_permissions, has_permission, Permission
from utils.misc import get_ip_address
from venues.models import Venue, VenueCategory, VenueConstraint

from . import fields
from .utils import is_staff


def _validate_field(self, field, value):
    if value is None:
        return None
    qs = self.Meta.model.objects.filter(
        tournament=self.context['tournament'], **{field: value}).exclude(id=getattr(self.instance, 'id', None))
    if qs.exists():
        raise serializers.ValidationError("Object with same value exists in the tournament")
    return value


def save_related(serializer, data, context, save_fields):
    s = serializer(many=isinstance(data, list), context=context)
    s._validated_data = data
    s._errors = []
    s.save(**save_fields)


def create_barcode(instance, barcode):
    checkin_model = type(instance).checkin_identifier.related.related_model
    checkin_model.objects.create(barcode=barcode, **{checkin_model.instance_attr: instance})


def handle_update_barcode(instance, validated_data):
    if barcode := validated_data.pop('checkin_identifier', {}).get('barcode', None):
        if ci := getattr(instance, 'checkin_identifier', None):
            ci.barcode = barcode
            ci.save()
        else:
            create_barcode(instance, barcode)


class AnswerSerializer(serializers.ModelSerializer):
    question = fields.TournamentHyperlinkedRelatedField(
        view_name='api-question-detail',
        queryset=Question.objects,
    )
    answer = fields.AnyField()

    class Meta:
        model = Answer
        fields = ('question', 'answer')

    def validate(self, data):
        # .parent is many=True, so .parent.parent is for the real parent
        model = self.parent.parent.Meta.model
        if data['question'].for_content_type != ContentType.objects.get_for_model(model):
            raise serializers.ValidationError({'question': 'Question is not for the correct model: %s' % model.__name__})

        # Convert answer to correct type
        typ = Question.ANSWER_TYPE_TYPES[data['question'].answer_type]
        if typ is datetime:
            try:
                data['answer'] = datetime.fromisoformat(data['answer'])
            except ValueError:
                raise serializers.ValidationError({'answer': 'The answer must be an ISO 8601 timestamp'})
        if type(data['answer']) is not typ:
            raise serializers.ValidationError({'answer': 'The answer must be of type %s' % typ.__name__})

        if typ is not datetime:
            data['answer'] = typ(data['answer'])

        if len(data['question'].choices) > 0:
            if typ is list and len(set(data['answer']) - set(data['question'].choices)) > 0:
                raise serializers.ValidationError({'answer': 'Multiple answers must be in set of options: %s' % ', '.join(data['question'].choices)})
            if data['answer'] not in data['question'].choices:
                raise serializers.ValidationError({'answer': 'Single answer must be in set of options: %s' % ', '.join(data['question'].choices)})
        if (data['question'].min_value is not None and data['answer'] < data['question'].min_value) or (data['question'].max_value is not None and data['answer'] > data['question'].max_value):
            raise serializers.ValidationError({'answer': 'Answer must be within range: [%s, %s]' % (data['question'].min_value, data['question'].max_value)})

        return super().validate(data)


class AdjAnswerSerializer(AnswerSerializer):
    question = fields.TournamentHyperlinkedRelatedField(
        view_name='api-feedbackquestion-detail',
        queryset=AdjudicatorFeedbackQuestion.objects,
    )


class RootSerializer(serializers.Serializer):
    class RootLinksSerializer(serializers.Serializer):
        v1 = serializers.HyperlinkedIdentityField(view_name='api-v1-root')

    _links = RootLinksSerializer(source='*', read_only=True)
    timezone = serializers.CharField(allow_blank=False, read_only=True)
    version = serializers.CharField()
    version_name = serializers.CharField()


class V1RootSerializer(serializers.Serializer):
    class V1LinksSerializer(serializers.Serializer):
        tournaments = serializers.HyperlinkedIdentityField(view_name='api-tournament-list')
        institutions = serializers.HyperlinkedIdentityField(view_name='api-global-institution-list')
        users = serializers.HyperlinkedIdentityField(view_name='api-user-list')

    _links = V1LinksSerializer(source='*', read_only=True)


class CheckinSerializer(serializers.Serializer):
    object = serializers.HyperlinkedIdentityField(view_name='api-root')
    barcode = serializers.CharField()
    checked = serializers.BooleanField()
    timestamp = serializers.DateTimeField()


class AvailabilitiesSerializer(serializers.ListSerializer):
    child = fields.ParticipantAvailabilityForeignKeyField(view_name='api-availability-list')


class TeamSideAllocationListSerializer(serializers.ListSerializer):
    def validate(self, attrs):
        teams = [allocation['team'] for allocation in attrs]
        if len(set(teams)) != len(teams):
            raise serializers.ValidationError("Each team can only be included once")
        return attrs


class TeamSideAllocationSerializer(serializers.ModelSerializer):
    team = fields.TournamentHyperlinkedRelatedField(view_name='api-team-detail', queryset=Team.objects.all())
    side = fields.SideChoiceField(allow_null=True,
        help_text="The side the team is pre-allocated, or null for no pre-allocation")

    class Meta:
        model = TeamSideAllocation
        fields = ('team', 'side')
        list_serializer_class = TeamSideAllocationListSerializer

    def validate_side(self, value):
        if value is not None and value not in self.context['tournament'].sides:
            raise serializers.ValidationError("Side is not valid for the tournament's format")
        return value


class VenueConstraintCategoryField(fields.TournamentHyperlinkedRelatedField):
    def lookup_kwargs(self):
        # Global institution requests have no tournament context.
        return super().lookup_kwargs() if 'tournament' in self.context else {}


class VenueConstraintSerializer(serializers.ModelSerializer):
    category = VenueConstraintCategoryField(view_name='api-venuecategory-detail', queryset=VenueCategory.objects.all())

    class Meta:
        model = VenueConstraint
        fields = ('category', 'priority')


class TournamentSerializer(serializers.ModelSerializer):

    url = serializers.HyperlinkedIdentityField(
        view_name='api-tournament-detail',
        lookup_field='slug', lookup_url_kwarg='tournament_slug')

    current_rounds = fields.TournamentHyperlinkedRelatedField(
        view_name='api-round-detail', read_only=True, many=True,
        lookup_field='seq', lookup_url_kwarg='round_seq',
    )

    class TournamentLinksSerializer(serializers.Serializer):
        rounds = serializers.HyperlinkedIdentityField(
            view_name='api-round-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        break_categories = serializers.HyperlinkedIdentityField(
            view_name='api-breakcategory-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        speaker_categories = serializers.HyperlinkedIdentityField(
            view_name='api-speakercategory-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        institutions = serializers.HyperlinkedIdentityField(
            view_name='api-institution-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        teams = serializers.HyperlinkedIdentityField(
            view_name='api-team-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        adjudicators = serializers.HyperlinkedIdentityField(
            view_name='api-adjudicator-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        speakers = serializers.HyperlinkedIdentityField(
            view_name='api-speaker-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        venues = serializers.HyperlinkedIdentityField(
            view_name='api-venue-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        venue_categories = serializers.HyperlinkedIdentityField(
            view_name='api-venuecategory-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        motions = serializers.HyperlinkedIdentityField(
            view_name='api-motion-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        feedback = serializers.HyperlinkedIdentityField(
            view_name='api-feedback-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        feedback_questions = serializers.HyperlinkedIdentityField(
            view_name='api-feedbackquestion-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        preferences = serializers.HyperlinkedIdentityField(
            view_name='tournamentpreferencemodel-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        schedule_events = serializers.HyperlinkedIdentityField(
            view_name='api-scheduleevent-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')
        action_log = serializers.HyperlinkedIdentityField(
            view_name='api-actionlogentry-list',
            lookup_field='slug', lookup_url_kwarg='tournament_slug')

    _links = TournamentLinksSerializer(source='*', read_only=True)

    class Meta:
        model = Tournament
        fields = '__all__'


class RoundSerializer(serializers.ModelSerializer):
    class RoundMotionSerializer(serializers.ModelSerializer):
        id = serializers.IntegerField(source='motion.pk', read_only=True)
        url = fields.TournamentHyperlinkedRelatedField(required=False,
            view_name='api-motion-detail', queryset=Motion.objects, source='motion')
        text = serializers.CharField(source='motion.text', max_length=500, required=False)
        reference = serializers.CharField(source='motion.reference', max_length=100, required=False)
        info_slide = serializers.CharField(source='motion.info_slide', required=False)
        info_slide_plain = serializers.CharField(source='motion.info_slide_plain', read_only=True)
        seq = serializers.IntegerField(read_only=True)

        class Meta:
            model = RoundMotion
            exclude = ('round', 'motion')

        def create(self, validated_data):
            motion_data = validated_data.pop('motion')
            if isinstance(motion_data, Motion):  # If passed in a URL - Becomes an object
                validated_data['motion'] = motion_data
            else:
                validated_data['motion'] = Motion(
                    text=motion_data['text'],
                    reference=motion_data['reference'],
                    info_slide=motion_data.get('info_slide', ''),
                    tournament=self.context['tournament'],
                )
                validated_data['motion'].save()

            return super().create(validated_data)

    class RoundLinksSerializer(serializers.Serializer):
        pairing = fields.TournamentHyperlinkedIdentityField(
            view_name='api-pairing-list',
            lookup_field='seq', lookup_url_kwarg='round_seq')
        availabilities = fields.TournamentHyperlinkedIdentityField(view_name='api-availability-list', lookup_field='seq', lookup_url_kwarg='round_seq')
        preformed_panels = fields.TournamentHyperlinkedIdentityField(view_name='api-preformedpanel-list', lookup_field='seq', lookup_url_kwarg='round_seq')
        side_allocations = fields.TournamentHyperlinkedIdentityField(view_name='api-sideallocation-list', lookup_field='seq', lookup_url_kwarg='round_seq')

    class TimeOrDateTimeField(serializers.DateTimeField):
        def to_internal_value(self, value):
            try:
                value = time.fromisoformat(value)
            except ValueError:
                return super().to_internal_value(value)

            value = datetime.combine(date.today(), value)
            return super().to_internal_value(value)

    class MotionsReleasedField(serializers.BooleanField):
        def to_representation(self, value):
            return value == Round.MotionsStatus.MOTIONS_RELEASED

        def to_internal_value(self, value):
            if value:
                return Round.MotionsStatus.MOTIONS_RELEASED
            else:
                return Round.MotionsStatus.NOT_RELEASED

    url = fields.TournamentHyperlinkedIdentityField(
        view_name='api-round-detail',
        lookup_field='seq', lookup_url_kwarg='round_seq')
    break_category = fields.TournamentHyperlinkedRelatedField(
        view_name='api-breakcategory-detail',
        queryset=BreakCategory.objects,
        allow_null=True, required=False)
    motions = RoundMotionSerializer(many=True, source='roundmotion_set', required=False)
    starts_at = TimeOrDateTimeField(required=False, allow_null=True)
    motions_released = MotionsReleasedField(required=False, allow_null=True, source='motions_status')
    _links = RoundLinksSerializer(source='*', read_only=True)
    schedule_group = serializers.IntegerField(required=False)

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=self.context['tournament'])
            if not with_permission(permission=Permission.VIEW_FEEDBACK_OVERVIEW):
                fields.pop('feedback_weight')

            # Can't show in a ListSerializer
            if not with_permission(permission=Permission.VIEW_MOTION) and (not isinstance(self.instance, Round) or self.instance.motions_status != Round.MotionsStatus.MOTIONS_RELEASED):
                fields.pop('motions')

        return fields

    class Meta:
        model = Round
        exclude = ('tournament',)

    validate_seq = partialmethod(_validate_field, 'seq')

    def validate(self, data):
        bc = data.get('break_category', getattr(self.instance, 'break_category', None))
        stage = data.get('stage', getattr(self.instance, 'stage', Round.Stage.PRELIMINARY))
        if (bc is None) == (stage == Round.Stage.ELIMINATION):
            # break category is None _XNOR_ stage is elimination
            raise serializers.ValidationError("Rounds are elimination iff they have a break category.")
        return super().validate(data)

    def create(self, validated_data):
        motions_data = validated_data.pop('roundmotion_set', [])
        validated_data['schedule_group'] = validated_data.get('schedule_group', validated_data['seq'])
        if len(motions_data) > 0 and not has_permission(self.context['request'].user, Permission.EDIT_MOTION, self.context['tournament']):
            raise serializers.PermissionDenied('Editing motions disallowed')

        round = super().create(validated_data)

        for i, motion in enumerate(motions_data, start=1):
            save_related(self.RoundMotionSerializer, motion, self.context, {'round': round, 'seq': i})

        return round

    def update(self, instance, validated_data):
        motions_data = validated_data.pop('roundmotion_set', [])
        if len(motions_data) > 0 and not has_permission(self.context['request'].user, Permission.EDIT_MOTION, self.context['tournament']):
            raise serializers.PermissionDenied('Editing motions disallowed')
        for i, roundmotion in enumerate(motions_data, start=1):
            roundmotion['seq'] = i

            motion = roundmotion['motion'].get('pk')
            if motion is None:
                motion = Motion(
                    text=roundmotion['motion']['text'],
                    reference=roundmotion['motion']['reference'],
                    info_slide=roundmotion['motion'].get('info_slide', ''),
                    tournament=instance.tournament,
                )
            else:
                motion.text = roundmotion['motion']['text']
                motion.reference = roundmotion['motion']['reference']
                motion.info_slide = roundmotion['motion'].get('info_slide', '')
            motion.save()
            RoundMotion.objects.update_or_create(round=instance, motion=motion, defaults={'seq': roundmotion['seq']})

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()
        return instance

    """Remove once DRF supports the serializer's structure"""
    def set_value(self, dictionary, keys, value):
        """
        Similar to Python's built in `dictionary[key] = value`,
        but takes a list of nested keys instead of a single key.
        set_value({'a': 1}, [], {'b': 2}) -> {'a': 1, 'b': 2}
        set_value({'a': 1}, ['x'], 2) -> {'a': 1, 'x': 2}
        set_value({'a': 1}, ['x', 'y'], 2) -> {'a': 1, 'x': {'y': 2}}
        """
        if not keys:
            dictionary.update(value)
            return
        for key in keys[:-1]:
            if key not in dictionary:
                dictionary[key] = {}
            elif type(dictionary[key]) is not dict:
                dictionary[key] = {'': dictionary[key]}
            dictionary = dictionary[key]

        if keys[-1] in dictionary and type(dictionary[keys[-1]]) is dict:
            dictionary[keys[-1]][''] = value
        else:
            dictionary[keys[-1]] = value

    def to_internal_value(self, data):
        """
        Dict of native values <- Dict of primitive datatypes.

        Copied from DRF while waiting for #8001/#7671 as the format is nested
        differently from the stock "set_value"
        """
        if not isinstance(data, Mapping):
            message = self.error_messages['invalid'].format(datatype=type(data).__name__)
            raise serializers.ValidationError({
                api_settings.NON_FIELD_ERRORS_KEY: [message],
            }, code='invalid')
        ret = OrderedDict()
        errors = OrderedDict()
        fields = self._writable_fields
        for field in fields:
            validate_method = getattr(self, 'validate_' + field.field_name, None)
            primitive_value = field.get_value(data)
            try:
                validated_value = field.run_validation(primitive_value)
                if validate_method is not None:
                    validated_value = validate_method(validated_value)
            except serializers.ValidationError as exc:
                errors[field.field_name] = exc.detail
            except DjangoValidationError as exc:
                errors[field.field_name] = get_error_detail(exc)
            except SkipField:
                pass
            else:
                self.set_value(ret, field.source_attrs, validated_value)

        if errors:
            raise serializers.ValidationError(errors)
        return ret


class MotionSerializer(serializers.ModelSerializer):
    class RoundsSerializer(serializers.ModelSerializer):
        # Should these be filtered if unreleased?
        round = fields.TournamentHyperlinkedRelatedField(view_name='api-round-detail',
            lookup_field='seq', lookup_url_kwarg='round_seq',
            queryset=Round.objects)

        class Meta:
            model = RoundMotion
            fields = ('round', 'seq')

    url = fields.TournamentHyperlinkedIdentityField(view_name='api-motion-detail')
    rounds = RoundsSerializer(many=True, source='roundmotion_set')
    info_slide_plain = serializers.CharField(read_only=True)

    class Meta:
        model = Motion
        exclude = ('tournament',)

    def create(self, validated_data):
        rounds_data = validated_data.pop('roundmotion_set')
        motion = super().create(validated_data)

        save_related(self.RoundsSerializer, rounds_data, self.context, {'motion': motion})

        return motion


class BreakCategorySerializer(serializers.ModelSerializer):

    class BreakCategoryLinksSerializer(serializers.Serializer):
        eligibility = fields.TournamentHyperlinkedIdentityField(
            view_name='api-breakcategory-eligibility')
        breaking_teams = fields.TournamentHyperlinkedIdentityField(
            view_name='api-breakcategory-break')

    url = fields.TournamentHyperlinkedIdentityField(
        view_name='api-breakcategory-detail')

    _links = BreakCategoryLinksSerializer(source='*', read_only=True)

    class Meta:
        model = BreakCategory
        exclude = ('tournament', 'breaking_teams')

    validate_slug = partialmethod(_validate_field, 'slug')
    validate_seq = partialmethod(_validate_field, 'seq')


class SpeakerCategorySerializer(serializers.ModelSerializer):

    class SpeakerCategoryLinksSerializer(serializers.Serializer):
        eligibility = fields.TournamentHyperlinkedIdentityField(
            view_name='api-speakercategory-eligibility', lookup_field='pk')

    url = fields.TournamentHyperlinkedIdentityField(
        view_name='api-speakercategory-detail', lookup_field='pk')
    _links = SpeakerCategoryLinksSerializer(source='*', read_only=True)

    class Meta:
        model = SpeakerCategory
        exclude = ('tournament',)

    validate_slug = partialmethod(_validate_field, 'slug')
    validate_seq = partialmethod(_validate_field, 'seq')


class BaseEligibilitySerializer(serializers.ModelSerializer):

    class Meta:
        read_only_fields = ('slug',)

    def update(self, instance, validated_data):
        participants = validated_data.get(self.Meta.participants_field, [])

        if self.partial:
            # Add teams to category, don't remove any
            getattr(self.instance, self.Meta.participants_field).add(*participants)
        else:
            getattr(self.instance, self.Meta.participants_field).set(participants)
        return self.instance


class BreakEligibilitySerializer(BaseEligibilitySerializer):

    team_set = fields.TournamentHyperlinkedRelatedField(
        many=True,
        queryset=Team.objects,
        view_name='api-team-detail',
    )

    class Meta(BaseEligibilitySerializer.Meta):
        model = BreakCategory
        participants_field = 'team_set'
        fields = ('slug', participants_field)


class SpeakerEligibilitySerializer(BaseEligibilitySerializer):

    speaker_set = fields.TournamentHyperlinkedRelatedField(
        many=True,
        queryset=Speaker.objects,
        view_name='api-speaker-detail',
        tournament_field='team__tournament',
    )

    class Meta(BaseEligibilitySerializer.Meta):
        model = SpeakerCategory
        participants_field = 'speaker_set'
        fields = ('slug', participants_field)


class BreakingTeamSerializer(serializers.ModelSerializer):
    team = fields.TournamentHyperlinkedRelatedField(view_name='api-team-detail', queryset=Team.objects)

    class Meta:
        model = BreakingTeam
        exclude = ('id', 'break_category')

    def validate_team(self, value):
        qs = BreakingTeam.objects.filter(
            break_category=self.context['break_category'], team=value).exclude(id=getattr(self.instance, 'id', None))
        if qs.exists():
            raise serializers.ValidationError("Object with same value already exists")
        return value


class PartialBreakingTeamSerializer(BreakingTeamSerializer):
    class Meta:
        model = BreakingTeam
        fields = ('team', 'remark')

    def validate_team(self, value):
        try:
            return self.context['break_category'].breakingteam_set.get(team=value)
        except BreakingTeam.DoesNotExist:
            raise serializers.ValidationError('Team is not included in break')

    def save(self, **kwargs):
        bt = self.validated_data['team']
        bt.remark = self.validated_data.get('remark', '')
        bt.save()
        return bt


class SpeakerSerializer(serializers.ModelSerializer):

    class SpeakerLinksSerializer(serializers.Serializer):
        checkin = fields.TournamentHyperlinkedIdentityField(tournament_field='team__tournament', view_name='api-speaker-checkin')

    url = fields.TournamentHyperlinkedIdentityField(tournament_field='team__tournament', view_name='api-speaker-detail')
    name = fields.AnonymisingParticipantNameField(max_length=Person._meta.get_field('name').max_length)
    team = fields.TournamentHyperlinkedRelatedField(view_name='api-team-detail', queryset=Team.objects)
    categories = fields.TournamentHyperlinkedRelatedField(
        many=True,
        default=list,
        view_name='api-speakercategory-detail',
        queryset=SpeakerCategory.objects,
    )
    _links = SpeakerLinksSerializer(source='*', read_only=True)
    barcode = serializers.CharField(source='checkin_identifier.barcode', required=False, allow_null=True)
    answers = AnswerSerializer(many=True, required=False)

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            t = self.context['tournament']
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=t)
            if not with_permission(permission=Permission.VIEW_PARTICIPANT_CONTACT):
                fields.pop('email')
                fields.pop('phone')
            if not with_permission(permission=Permission.VIEW_PARTICIPANT_GENDER):
                fields.pop('gender')
                fields.pop('pronoun')
            if not with_permission(permission=Permission.VIEW_PRIVATE_URLS):
                fields.pop('url_key')
            if not with_permission(permission=Permission.VIEW_CHECKIN):
                fields.pop('barcode')

            if not with_permission(permission=Permission.VIEW_CUSTOM_ANSWERS):
                fields.pop('answers')

            if not with_permission(permission=Permission.VIEW_PARTICIPANT_DECODED) and t.pref('participant_code_names') == 'everywhere':
                fields.pop('name')

        return fields

    class Meta:
        model = Speaker
        fields = '__all__'

    def validate(self, data):
        if not is_staff(self.context):
            allowed_cts = ContentType.objects.filter(Q(app_label='participants', model='speaker') | Q(app_label='participants', model='person'))
            required_questions = self.context['tournament'].question_set.filter(required=True, for_content_type_id__in=allowed_cts)
            answers = data.get('answers', [])

            if len(set(required_questions) - set(a['question'] for a in answers)) > 0:
                raise serializers.ValidationError("Answer to required question is missing")

        return super().validate(data)

    def create(self, validated_data):
        barcode = validated_data.pop('checkin_identifier', {}).get('barcode', None)
        url_key = validated_data.pop('url_key', None)
        answers = validated_data.pop('answers', [])

        if url_key is not None and len(url_key) != 0:  # Let an empty string be null for the uniqueness constraint
            validated_data['url_key'] = url_key

        speaker = super().create(validated_data)

        if barcode:
            create_barcode(speaker, barcode)

        if url_key is None:
            populate_url_keys([speaker])

        if validated_data.get('code_name') is None:
            populate_code_names([speaker])

        save_related(AnswerSerializer, answers, self.context, {'content_object': speaker})

        return speaker

    def update(self, instance, validated_data):
        save_related(AnswerSerializer, validated_data.pop('answers', []), self.context, {'content_object': instance})
        handle_update_barcode(instance, validated_data)
        if validated_data.get('url_key') == '':
            validated_data['url_key'] = None
        return super().update(instance, validated_data)


class ConflictSerializerMixin:
    conflict_fields = ()

    def get_fields(self):
        fields = super().get_fields()
        for name in self.conflict_fields:
            # Copy the existing field to preserve URL validation and queryset restrictions.
            # Keep it independent so removal-only settings don't affect the original field.
            field = deepcopy(fields[name])
            field.required = False
            field.default = serializers.empty
            field.write_only = True
            field.help_text = f"Remove these {name.removesuffix('_conflicts')} conflicts. Missing conflicts are ignored."
            fields['remove_' + name] = field
        return fields

    def validate(self, data):
        for name in self.conflict_fields:
            removal = 'remove_' + name
            if removal in data and not self.partial:
                raise serializers.ValidationError({removal: 'Conflict removal lists are only supported with PATCH.'})
            if set(data.get(name, [])) & set(data.get(removal, [])):
                raise serializers.ValidationError({removal: 'Cannot add and remove the same conflict.'})
        return super().validate(data)

    def update(self, instance, validated_data):
        if self.partial:
            for name in self.conflict_fields:
                relation = getattr(instance, name)
                relation.add(*validated_data.pop(name, []))
                relation.remove(*validated_data.pop('remove_' + name, []))
        return super().update(instance, validated_data)


class VenueConstraintSerializerMixin:
    def get_fields(self):
        fields = super().get_fields()
        constraints = fields.get('venue_constraints')
        if constraints is None or not constraints.read_only:
            # Reuse category URL validation; removing a constraint doesn't require its priority.
            fields['remove_venue_constraints'] = serializers.ManyRelatedField(
                child_relation=VenueConstraintSerializer().get_fields()['category'],
                required=False, write_only=True,
                help_text='Remove constraints for these venue categories, regardless of priority. Missing constraints are ignored.',
            )
        return fields

    def validate(self, data):
        removal = 'remove_venue_constraints'
        if removal in data and not self.partial:
            raise serializers.ValidationError({removal: 'Constraint removal lists are only supported with PATCH.'})
        if {constraint['category'] for constraint in data.get('venue_constraints', [])} & set(data.get(removal, [])):
            raise serializers.ValidationError({removal: 'Cannot add and remove constraints for the same category.'})
        return super().validate(data)

    def update(self, instance, validated_data):
        if self.partial:
            instance.venue_constraints.filter(category__in=validated_data.pop('remove_venue_constraints', [])).delete()
        return super().update(instance, validated_data)


class AdjudicatorSerializer(ConflictSerializerMixin, VenueConstraintSerializerMixin, serializers.ModelSerializer):
    conflict_fields = ('institution_conflicts', 'adjudicator_conflicts', 'team_conflicts')

    class AdjudicatorLinksSerializer(serializers.Serializer):
        checkin = fields.TournamentHyperlinkedIdentityField(view_name='api-adjudicator-checkin')

    url = fields.TournamentHyperlinkedIdentityField(view_name='api-adjudicator-detail')
    name = fields.AnonymisingParticipantNameField(max_length=Person._meta.get_field('name').max_length)
    institution = serializers.HyperlinkedRelatedField(
        allow_null=True,
        view_name='api-global-institution-detail',
        queryset=Institution.objects,
    )

    institution_conflicts = serializers.HyperlinkedRelatedField(
        many=True,
        default=list,
        view_name='api-global-institution-detail',
        queryset=Institution.objects,
    )
    team_conflicts = fields.TournamentHyperlinkedRelatedField(
        many=True,
        default=list,
        view_name='api-team-detail',
        queryset=Team.objects,
    )
    adjudicator_conflicts = fields.TournamentHyperlinkedRelatedField(
        many=True,
        default=list,
        view_name='api-adjudicator-detail',
        queryset=Adjudicator.objects,
    )
    venue_constraints = VenueConstraintSerializer(many=True, required=False)
    _links = AdjudicatorLinksSerializer(source='*', read_only=True)
    barcode = serializers.CharField(source='checkin_identifier.barcode', required=False, allow_null=True)
    answers = AnswerSerializer(many=True, required=False)

    def get_fields(self):
        fields = super().get_fields()

        # Remove private fields in the public endpoint if needed
        if not is_staff(self.context):
            t = self.context['tournament']
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=t)

            if not with_permission(permission=Permission.VIEW_ADJ_INST_CONFLICTS):
                fields.pop('institution_conflicts')
                fields.pop('remove_institution_conflicts')
            if not with_permission(permission=Permission.VIEW_ADJ_TEAM_CONFLICTS):
                fields.pop('team_conflicts')
                fields.pop('remove_team_conflicts')
            if not with_permission(permission=Permission.VIEW_ADJ_ADJ_CONFLICTS):
                fields.pop('adjudicator_conflicts')
                fields.pop('remove_adjudicator_conflicts')
            if not with_permission(permission=Permission.VIEW_ROOMCONSTRAINTS):
                fields.pop('venue_constraints')
                fields.pop('remove_venue_constraints')

            if not with_permission(permission=Permission.VIEW_PARTICIPANT_INST) and not t.pref('show_adjudicator_institutions'):
                fields.pop('institution')
            if not with_permission(permission=Permission.VIEW_ADJ_BREAK) and not t.pref('public_breaking_adjs'):
                fields.pop('breaking')
            if not with_permission(permission=Permission.VIEW_PARTICIPANT_DECODED) and t.pref('participant_code_names') == 'everywhere':
                fields.pop('name')

            if not with_permission(permission=Permission.VIEW_FEEDBACK_OVERVIEW):
                fields.pop('base_score')
                fields.pop('trainee')

            if not with_permission(permission=Permission.VIEW_PARTICIPANT_CONTACT):
                fields.pop('email')
                fields.pop('phone')
            if not with_permission(permission=Permission.VIEW_PARTICIPANT_GENDER):
                fields.pop('gender')
                fields.pop('pronoun')
            if not with_permission(permission=Permission.VIEW_PRIVATE_URLS):
                fields.pop('url_key')
            if not with_permission(permission=Permission.VIEW_CHECKIN):
                fields.pop('barcode')

            if not with_permission(permission=Permission.VIEW_CUSTOM_ANSWERS):
                fields.pop('answers')

        return fields

    class Meta:
        model = Adjudicator
        exclude = ('tournament',)

    def validate(self, data):
        if not is_staff(self.context):
            allowed_cts = ContentType.objects.filter(Q(app_label='participants', model='adjudicator') | Q(app_label='participants', model='person'))
            required_questions = self.context['tournament'].question_set.filter(required=True, for_content_type_id__in=allowed_cts)
            answers = data.get('answers', [])

            if len(set(required_questions) - set(a['question'] for a in answers)) > 0:
                raise serializers.ValidationError("Answer to required question is missing")

        return super().validate(data)

    def create(self, validated_data):
        venue_constraints = validated_data.pop('venue_constraints', [])
        barcode = validated_data.pop('checkin_identifier', {}).get('barcode', None)
        url_key = validated_data.pop('url_key', None)
        answers = validated_data.pop('answers', [])

        if url_key is not None and len(url_key) != 0:  # Let an empty string be null for the uniqueness constraint
            validated_data['url_key'] = url_key

        adj = super().create(validated_data)

        save_related(VenueConstraintSerializer, venue_constraints, self.context, {'subject': adj})

        if barcode:
            create_barcode(adj, barcode)

        if url_key is None:  # If explicitly null (and not just an empty string)
            populate_url_keys([adj])

        if validated_data.get('code_name') is None:
            populate_code_names([adj])

        if adj.institution is not None:
            adj.adjudicatorinstitutionconflict_set.get_or_create(institution=adj.institution)

        save_related(AnswerSerializer, answers, self.context, {'content_object': adj})

        return adj

    @transaction.atomic
    def update(self, instance, validated_data):
        save_related(VenueConstraintSerializer, validated_data.pop('venue_constraints', []), self.context, {'subject': instance})
        save_related(AnswerSerializer, validated_data.pop('answers', []), self.context, {'content_object': instance})
        handle_update_barcode(instance, validated_data)
        if validated_data.get('url_key') == '':
            validated_data['url_key'] = None

        if 'base_score' in validated_data and validated_data['base_score'] != instance.base_score:
            AdjudicatorBaseScoreHistory.objects.create(
                adjudicator=instance, round=self.context['tournament'].current_round, score=validated_data['base_score'])

        return super().update(instance, validated_data)


class TeamSerializer(ConflictSerializerMixin, VenueConstraintSerializerMixin, serializers.ModelSerializer):
    conflict_fields = ('institution_conflicts',)

    class TeamSpeakerSerializer(SpeakerSerializer):
        team = None

        class Meta:
            model = Speaker
            exclude = ('team',)

    url = fields.TournamentHyperlinkedIdentityField(view_name='api-team-detail')
    institution = serializers.HyperlinkedRelatedField(
        allow_null=True,
        view_name='api-global-institution-detail',
        queryset=Institution.objects,
        required=False,
    )
    break_categories = fields.TournamentHyperlinkedRelatedField(
        many=True,
        view_name='api-breakcategory-detail',
        queryset=BreakCategory.objects,
        required=False,
    )

    institution_conflicts = serializers.HyperlinkedRelatedField(
        many=True,
        view_name='api-global-institution-detail',
        queryset=Institution.objects,
        required=False,
    )

    venue_constraints = VenueConstraintSerializer(many=True, required=False)
    answers = AnswerSerializer(many=True, required=False)
    speakers = TeamSpeakerSerializer(many=True, required=False)

    class Meta:
        model = Team
        exclude = ('tournament', 'type')

    def get_fields(self):
        fields = super().get_fields()

        # Remove private fields in the public endpoint if needed
        if not is_staff(self.context):
            t = self.context['tournament']
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=t)

            if not with_permission(permission=Permission.VIEW_TEAM_INST_CONFLICTS):
                fields.pop('institution_conflicts')
                fields.pop('remove_institution_conflicts')
            if not with_permission(permission=Permission.VIEW_ROOMCONSTRAINTS):
                fields.pop('venue_constraints')
                fields.pop('remove_venue_constraints')

            if not with_permission(permission=Permission.VIEW_CUSTOM_ANSWERS):
                fields.pop('answers')

            if not with_permission(permission=Permission.VIEW_DECODED_TEAMS) and t.pref('team_code_names') in ('admin-tooltips-code', 'admin-tooltips-real', 'everywhere'):
                fields.pop('institution')
                fields.pop('use_institution_prefix')
                fields.pop('reference')
                fields.pop('short_reference')
                fields.pop('short_name')
                fields.pop('long_name')
            elif not with_permission(permission=Permission.VIEW_PARTICIPANT_INST) and not t.pref('show_team_institutions'):
                fields.pop('institution')
                fields.pop('use_institution_prefix')

            if not t.pref('public_break_categories'):
                fields.pop('break_categories')

        return fields

    validate_emoji = partialmethod(_validate_field, 'emoji')

    def validate(self, data):
        if data.get('institution') is None and data.get('use_institution_prefix', False):
            raise serializers.ValidationError("Cannot include institution prefix without institution.")

        if not is_staff(self.context):
            allowed_cts = ContentType.objects.filter(Q(app_label='participants', model='team'))
            required_questions = self.context['tournament'].question_set.filter(required=True, for_content_type_id__in=allowed_cts)
            answers = data.get('answers', [])

            if len(set(required_questions) - set(a['question'] for a in answers)) > 0:
                raise serializers.ValidationError("Answer to required question is missing")

        team = self.instance if self.instance is not None else Team()
        institution = data.get('institution', team.institution)
        # Full writes also check explicit references for unaffiliated teams.
        if institution is not None or (not self.partial and 'reference' in data):
            duplicates = Team.objects.all_with_unconfirmed.filter(
                tournament=self.context['tournament'],
                reference=data.get('reference', team.reference),
                institution=institution,
            ).exclude(pk=team.pk)
            if duplicates.exists():
                raise serializers.ValidationError("Team with same reference and institution exists in the tournament")

        return super().validate(data)

    def create(self, validated_data):
        """Four things must be done, excluding saving the Team object:
        1. Create the short_reference based on 'reference',
        2. Create emoji/code name if not stated,
        3. Create the speakers.
        4. Add institution conflict"""

        if validated_data.get('short_reference') is None:
            validated_data['short_reference'] = validated_data.get('reference', '')[:34]

        speakers_data = validated_data.pop('speakers', [])
        break_categories = validated_data.pop('break_categories', [])
        venue_constraints = validated_data.pop('venue_constraints', [])
        answers = validated_data.pop('answers', [])

        emoji, code_name = pick_unused_emoji(validated_data['tournament'].id)
        if 'emoji' not in validated_data or validated_data.get('emoji') is None:
            validated_data['emoji'] = emoji
        if 'code_name' not in validated_data or validated_data.get('code_name') is None:
            validated_data['code_name'] = code_name

        if validated_data['emoji'] == '':
            validated_data['emoji'] = None  # Must convert to null to avoid uniqueness errors

        team = super().create(validated_data)

        # Add general break categories
        team.break_categories.set(list(BreakCategory.objects.filter(
            tournament=team.tournament, is_general=True,
        ).exclude(pk__in=[bc.pk for bc in break_categories])) + break_categories)

        # The data is passed to the sub-serializer so that it handles categories
        save_related(SpeakerSerializer, speakers_data, self.context, {'team': team})
        save_related(VenueConstraintSerializer, venue_constraints, self.context, {'subject': team})
        save_related(AnswerSerializer, answers, self.context, {'content_object': team})

        if team.institution is not None:
            team.teaminstitutionconflict_set.get_or_create(institution=team.institution)

        return team

    @transaction.atomic
    def update(self, instance, validated_data):
        save_related(SpeakerSerializer, validated_data.pop('speakers', []), self.context, {'team': instance})
        save_related(VenueConstraintSerializer, validated_data.pop('venue_constraints', []), self.context, {'subject': instance})
        save_related(AnswerSerializer, validated_data.pop('answers', []), self.context, {'content_object': instance})

        return super().update(instance, validated_data)


class InstitutionSerializer(VenueConstraintSerializerMixin, serializers.ModelSerializer):
    url = serializers.HyperlinkedIdentityField(view_name='api-global-institution-detail')
    region = fields.CreatableSlugRelatedField(slug_field='name', queryset=Region.objects, required=False, allow_null=True)

    class Meta:
        model = Institution
        fields = '__all__'

    @transaction.atomic
    def update(self, instance, validated_data):
        return super().update(instance, validated_data)


class PerTournamentInstitutionSerializer(InstitutionSerializer):
    class CoachSerializer(serializers.ModelSerializer):
        answers = AnswerSerializer(many=True, required=False)

        class Meta:
            model = Coach
            exclude = ('tournament_institution',)

        def get_fields(self):
            fields = super().get_fields()

            if not is_staff(self.context):
                t = self.context['tournament']
                with_permission = partial(has_permission, user=self.context['request'].user, tournament=t)

                if not with_permission(permission=Permission.VIEW_PARTICIPANT_CONTACT):
                    fields.pop('email')
                    fields.pop('phone')
                if not with_permission(permission=Permission.VIEW_PARTICIPANT_GENDER):
                    fields.pop('gender')
                    fields.pop('pronoun')
                if not with_permission(permission=Permission.VIEW_PRIVATE_URLS):
                    fields.pop('url_key')

                if not with_permission(permission=Permission.VIEW_CUSTOM_ANSWERS):
                    fields.pop('answers')

                if not with_permission(permission=Permission.VIEW_PARTICIPANT_DECODED) and t.pref('participant_code_names') == 'everywhere':
                    fields.pop('name')

            return fields

    teams = fields.TournamentHyperlinkedRelatedField(
        source='team_set',
        many=True,
        view_name='api-team-detail',
        required=False,
    )
    adjudicators = fields.TournamentHyperlinkedRelatedField(
        source='adjudicator_set',
        many=True,
        view_name='api-adjudicator-detail',
        required=False,
    )
    answers = AnswerSerializer(many=True, required=False, allow_null=True, source='tournament.answers')
    coaches = CoachSerializer(many=True, required=False, allow_null=True, source='tournament.coach_set')
    teams_requested = serializers.IntegerField(required=False, allow_null=True, source='tournament.teams_requested')
    teams_allocated = serializers.IntegerField(required=False, allow_null=True, source='tournament.teams_allocated')
    adjudicators_requested = serializers.IntegerField(required=False, allow_null=True, source='tournament.adjudicators_requested')
    adjudicators_allocated = serializers.IntegerField(required=False, allow_null=True, source='tournament.adjudicators_allocated')
    venue_constraints = VenueConstraintSerializer(many=True, read_only=True)

    def get_fields(self):
        fields = super().get_fields()

        if not is_staff(self.context):
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=self.context['tournament'])
            if not with_permission(permission=Permission.VIEW_PARTICIPANT_INST):
                fields.pop('teams')
                fields.pop('adjudicators')
            if not with_permission(permission=Permission.VIEW_ROOMCONSTRAINTS):
                fields.pop('venue_constraints')

        return fields


class VenueSerializer(serializers.ModelSerializer):

    class VenueLinksSerializer(serializers.Serializer):
        checkin = fields.TournamentHyperlinkedIdentityField(view_name='api-venue-checkin')

    url = fields.TournamentHyperlinkedIdentityField(view_name='api-venue-detail')
    categories = fields.TournamentHyperlinkedRelatedField(
        source='venuecategory_set', many=True,
        default=list,
        view_name='api-venuecategory-detail',
        queryset=VenueCategory.objects,
    )
    display_name = serializers.ReadOnlyField()
    external_url = serializers.URLField(source='url', required=False, allow_blank=True)
    barcode = serializers.CharField(source='checkin_identifier.barcode', required=False, allow_null=True)
    _links = VenueLinksSerializer(source='*', read_only=True)

    class Meta:
        model = Venue
        exclude = ('tournament',)

    def create(self, validated_data):
        barcode = validated_data.pop('checkin_identifier', {}).get('barcode', None)
        venue = super().create(validated_data)

        if barcode:
            create_barcode(venue, barcode)

        return venue

    def update(self, instance, validated_data):
        handle_update_barcode(instance, validated_data)
        return super().update(instance, validated_data)


class VenueCategorySerializer(serializers.ModelSerializer):
    url = fields.TournamentHyperlinkedIdentityField(view_name='api-venuecategory-detail')
    venues = fields.TournamentHyperlinkedRelatedField(
        many=True,
        default=list,
        view_name='api-venue-detail',
        queryset=Venue.objects,
    )

    class Meta:
        model = VenueCategory
        exclude = ('tournament',)


class ScheduleEventSerializer(serializers.ModelSerializer):
    url = fields.TournamentHyperlinkedIdentityField(view_name='api-scheduleevent-detail')
    display_title = serializers.CharField(read_only=True)
    round = fields.TournamentHyperlinkedRelatedField(
        view_name='api-round-detail',
        lookup_field='seq',
        lookup_url_kwarg='round_seq',
        queryset=Round.objects,
        allow_null=True,
        required=False,
    )

    class Meta:
        model = ScheduleEvent
        exclude = ('tournament',)


class ActionLogEntrySerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        if getattr(instance, 'restricted', False):
            fields = ('id', 'type', 'timestamp', 'user', 'agent')
            return {'restricted': True, **{
                name: self.fields[name].to_representation(getattr(instance, name)) if getattr(instance, name) is not None else None
                for name in fields
            }}
        return super().to_representation(instance)

    url = fields.TournamentHyperlinkedIdentityField(view_name='api-actionlogentry-detail')
    round = fields.TournamentHyperlinkedRelatedField(
        view_name='api-round-detail', lookup_field='seq', lookup_url_kwarg='round_seq', read_only=True, allow_null=True)
    object = fields.ActionLogContentObjectField(source='content_object')
    content_type = serializers.SerializerMethodField()
    object_repr = serializers.SerializerMethodField()
    change_data = serializers.SerializerMethodField()

    def get_object_repr(self, obj) -> Optional[str]:
        return display_snapshot(obj)

    @extend_schema_field(ActionChangeDataSerializer(allow_null=True))
    def get_change_data(self, obj):
        return display_changes(obj)

    def get_content_type(self, obj) -> Optional[str]:
        if obj.content_type_id:
            return f'{obj.content_type.app_label}.{obj.content_type.model}'
        return None

    class Meta:
        model = ActionLogEntry
        fields = ('id', 'url', 'type', 'timestamp', 'user', 'ip_address', 'agent', 'round', 'object',
                  'content_type', 'object_id', 'object_repr', 'change_data')

    def get_fields(self):
        fields = super().get_fields()
        # IP addresses are only shown to staff, as in the Edit Database area.
        # The schema is generated without a view, so it keeps the field.
        if 'view' in self.context and not self.context['request'].user.is_staff:
            fields.pop('ip_address')

        return fields


def get_metrics_field_type(generator):
    return {
        'type': 'array',
        'items': {
            'type': 'object',
            'properties': {
                'metric': {'type': 'string', 'enum': list(generator.metric_annotator_classes.keys())},
                'value': {'type': 'number'},
            },
        },
    }


class BaseStandingsSerializer(serializers.Serializer):
    rank = serializers.SerializerMethodField()
    tied = serializers.SerializerMethodField()
    metrics = serializers.SerializerMethodField()

    def get_rank(self, obj) -> Optional[int]:
        return obj.rankings['rank'][0] if 'rank' in obj.rankings else None

    def get_tied(self, obj) -> Optional[bool]:
        return obj.rankings['rank'][1] if 'rank' in obj.rankings else None

    def get_metrics(self, obj) -> list:
        return [{'metric': s, 'value': v} for s, v in obj.metrics.items()]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class TeamStandingsSerializer(BaseStandingsSerializer):
    team = fields.TournamentHyperlinkedRelatedField(view_name='api-team-detail', queryset=Team.objects)

    @extend_schema_field(get_metrics_field_type(TeamStandingsGenerator))
    def get_metrics(self, obj) -> list:
        return super().get_metrics(obj)


class SpeakerStandingsSerializer(BaseStandingsSerializer):
    speaker = fields.AnonymisingHyperlinkedTournamentRelatedField(view_name='api-speaker-detail', anonymous_source='anonymous')

    @extend_schema_field(get_metrics_field_type(SpeakerStandingsGenerator))
    def get_metrics(self, obj) -> list:
        return super().get_metrics(obj)


class AdjudicatorStandingsRoundSerializer(serializers.Serializer):
    """One round's score in adjudicator standings."""
    round = fields.TournamentHyperlinkedRelatedField(
        view_name='api-round-detail',
        lookup_field='seq', lookup_url_kwarg='round_seq',
        queryset=Round.objects,
        source='debate.round',
    )
    type = serializers.ChoiceField(choices=DebateAdjudicator.TYPE_CHOICES)
    score = serializers.FloatField()


class AdjudicatorStandingsSerializer(serializers.Serializer):
    """Adjudicator standings with per-round scores. Field visibility for public is conditioned on adjudicators_tab_released and adjudicators_tab_shows."""
    adjudicator = fields.TournamentHyperlinkedRelatedField(
        view_name='api-adjudicator-detail',
        queryset=Adjudicator.objects,
        source='*',
    )
    rounds = AdjudicatorStandingsRoundSerializer(many=True, source='debateadjudicator_set')
    base_score = serializers.FloatField()
    final_score = serializers.FloatField()

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            t = self.context['tournament']
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=self.context['tournament'])
            if not with_permission(permission=Permission.VIEW_FEEDBACK_OVERVIEW):
                if t.pref('adjudicators_tab_shows') == 'test':
                    fields.pop('rounds')
                    fields.pop('final_score')
                if t.pref('adjudicators_tab_shows') == 'final':
                    fields.pop('rounds')
                    fields.pop('base_score')

        return fields


class DebateAdjudicatorSerializer(serializers.Serializer):
    adjudicators = Adjudicator.objects
    chair = fields.TournamentHyperlinkedRelatedField(view_name='api-adjudicator-detail', queryset=adjudicators)
    panellists = fields.TournamentHyperlinkedRelatedField(many=True, view_name='api-adjudicator-detail', queryset=adjudicators)
    trainees = fields.TournamentHyperlinkedRelatedField(many=True, view_name='api-adjudicator-detail', queryset=adjudicators)

    def save(self, **kwargs):
        aa = kwargs['debate'].adjudicators
        aa.chair = self.validated_data.get('chair')
        aa.panellists = self.validated_data.get('panellists')
        aa.trainees = self.validated_data.get('trainees')
        aa.save()
        return aa


class RoundPairingSerializer(serializers.ModelSerializer):
    class DebateTeamSerializer(serializers.ModelSerializer):
        team = fields.TournamentHyperlinkedRelatedField(view_name='api-team-detail', queryset=Team.objects)
        side = fields.SideChoiceField(required=False)

        def get_fields(self):
            fields = super().get_fields()
            if not is_staff(self.context):
                if not has_permission(self.context['request'].user, Permission.VIEW_ADMIN_DRAW, self.context['tournament']):
                    fields.pop('flags')
            return fields

        class Meta:
            model = DebateTeam
            fields = ('team', 'side', 'flags')

        def save(self, **kwargs):
            seq = kwargs.pop('seq')
            if 'side' not in self.validated_data:
                self.validated_data['side'] = kwargs.get('side', seq)
            return super().save(**kwargs)

    class PairingLinksSerializer(serializers.Serializer):
        ballots = fields.RoundHyperlinkedIdentityField(
            view_name='api-ballot-list',
            lookup_field='pk', lookup_url_kwarg='debate_pk')
        checkin = fields.RoundHyperlinkedIdentityField(
            view_name='api-debate-checkin',
            lookup_field='pk', lookup_url_kwarg='debate_pk')

    url = fields.RoundHyperlinkedIdentityField(view_name='api-pairing-detail', lookup_url_kwarg='debate_pk')
    venue = fields.TournamentHyperlinkedRelatedField(view_name='api-venue-detail', queryset=Venue.objects,
        required=False, allow_null=True)
    teams = DebateTeamSerializer(many=True, source='debateteam_set')
    adjudicators = DebateAdjudicatorSerializer(required=False, allow_null=True)

    barcode = serializers.CharField(source='checkin_identifier.barcode', required=False, allow_null=True)

    _links = PairingLinksSerializer(source='*', read_only=True)

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            with_permission = partial(has_permission, user=self.context['request'].user, tournament=self.context['tournament'])
            if not with_permission(permission=Permission.VIEW_ADMIN_DRAW):
                fields.pop('bracket')
                fields.pop('room_rank')
                fields.pop('importance')
                fields.pop('result_status')
                fields.pop('flags')

                if self.context['round'].draw_status == Round.Status.TEAMS_RELEASED:
                    fields.pop('adjudicators')

        return fields

    class Meta:
        model = Debate
        exclude = ('round',)

    def create(self, validated_data):
        teams_data = validated_data.pop('debateteam_set', [])
        adjs_data = validated_data.pop('adjudicators', None)
        barcode = validated_data.pop('checkin_identifier', {}).get('barcode', None)

        user = self.context['request'].user
        tournament = self.context['tournament']

        validated_data['round'] = self.context['round']
        debate = super().create(validated_data)

        if barcode:
            create_barcode(debate, barcode)

        for i, team in enumerate(teams_data):
            save_related(self.DebateTeamSerializer, team, self.context, {'debate': debate, 'seq': i})

        if adjs_data is not None and has_permission(user, Permission.EDIT_DEBATEADJUDICATORS, tournament):
            save_related(DebateAdjudicatorSerializer, adjs_data, self.context, {'debate': debate})

        return debate

    def update(self, instance, validated_data):
        handle_update_barcode(instance, validated_data)
        dt_set = validated_data.pop('debateteam_set', [])
        user = self.context['request'].user
        tournament = self.context['tournament']

        if has_permission(user, Permission.EDIT_DEBATETEAMS, tournament):
            for team in dt_set:
                try:
                    defaults = {'team': team.get('team')}
                    if 'flags' in team:
                        defaults['flags'] = team['flags']
                    DebateTeam.objects.update_or_create(debate=instance, side=team.get('side'), defaults=defaults)
                except (IntegrityError, TypeError) as e:
                    raise serializers.ValidationError(e)

        if (adjs_data := validated_data.pop('adjudicators', None)) is not None and has_permission(user, Permission.EDIT_DEBATEADJUDICATORS, tournament):
            save_related(DebateAdjudicatorSerializer, adjs_data, self.context, {'debate': instance})

        return super().update(instance, validated_data)


class DrawGenerationSerializer(serializers.Serializer):
    class OptionsSerializer(serializers.Serializer):
        avoid_institution = serializers.BooleanField(required=False)
        avoid_history = serializers.BooleanField(required=False)
        history_penalty = serializers.IntegerField(required=False)
        institution_penalty = serializers.IntegerField(required=False)
        pullup_debates_penalty = serializers.IntegerField(required=False)
        side_penalty = serializers.IntegerField(required=False)
        pairing_penalty = serializers.IntegerField(required=False)
        side_allocations = serializers.ChoiceField(choices=DrawSideAllocations.choices, required=False, help_text=DrawSideAllocations.help_text)
        avoid_conflicts = serializers.ChoiceField(choices=DrawAvoidConflicts.choices, required=False, help_text=DrawAvoidConflicts.help_text)
        odd_bracket = serializers.ChoiceField(choices=DrawOddBracket.choices, required=False, help_text=DrawOddBracket.help_text)
        pairing_method = serializers.ChoiceField(choices=DrawPairingMethod.choices, required=False, help_text=DrawPairingMethod.help_text)
        pullup_restriction = serializers.ChoiceField(choices=DrawPullupRestriction.choices, required=False, help_text=DrawPullupRestriction.help_text)
        pullup = serializers.ChoiceField(choices=BPPullupDistribution.choices, required=False, help_text=BPPullupDistribution.help_text)
        position_cost = serializers.ChoiceField(choices=BPPositionCost.choices, required=False, help_text=BPPositionCost.help_text)
        assignment_method = serializers.ChoiceField(choices=BPAssignmentMethod.choices, required=False, help_text=BPAssignmentMethod.help_text)
        renyi_order = serializers.FloatField(required=False)
        exponent = serializers.FloatField(required=False)
        max_times_on_one_side = serializers.IntegerField(min_value=0, required=False)
        pullup_penalty = serializers.IntegerField(min_value=0, required=False)
        bracket_penalty = serializers.IntegerField(min_value=0, required=False, help_text=DrawBracketPenalty.help_text)

    draw_type = serializers.ChoiceField(choices=Round.DrawType.choices, required=False, help_text=Round._meta.get_field('draw_type').help_text)
    options = OptionsSerializer(required=False, help_text="Options for draw generation; defaults to tournament preferences")

    def save(self, **kwargs):
        try:
            with transaction.atomic():
                try:
                    round = Round.objects.select_for_update(nowait=True).get(pk=self.context['round'].pk)
                except DatabaseError as e:
                    raise serializers.ValidationError("Draw is already getting generated", code=409) from e
                if round.draw_status != Round.Status.NONE:
                    raise serializers.ValidationError("There is already a draw", code=409)

                draw_type = self.validated_data.get('draw_type', round.draw_type)
                if draw_type != round.draw_type:
                    round.draw_type = draw_type
                    try:
                        round.clean()
                    except DjangoValidationError as e:
                        raise serializers.ValidationError(get_error_detail(e)) from e
                    # Round-robin generation queries rounds by their saved draw type.
                    round.save(update_fields=['draw_type'])

                return DrawManager(round).create(self.validated_data.get('options', {}))
        except DrawUserError as e:
            raise serializers.ValidationError(str(e)) from e


class FeedbackQuestionSerializer(serializers.ModelSerializer):
    url = fields.TournamentHyperlinkedIdentityField(view_name='api-feedbackquestion-detail')
    question = fields.TournamentHyperlinkedIdentityField(view_name='api-question-detail')

    class Meta:
        model = AdjudicatorFeedbackQuestion
        exclude = ('tournament',)

    validate_reference = partialmethod(_validate_field, 'reference')
    validate_seq = partialmethod(_validate_field, 'seq')


class QuestionSerializer(serializers.ModelSerializer):
    url = fields.TournamentHyperlinkedIdentityField(view_name='api-question-detail')

    class Meta:
        model = Question
        exclude = ('tournament',)

    validate_reference = partialmethod(_validate_field, 'reference')
    validate_seq = partialmethod(_validate_field, 'seq')


class FeedbackSerializer(serializers.ModelSerializer):

    class SubmitterSourceField(fields.BaseSourceField):
        field_source_name = 'source'
        models = {
            'api-adjudicator-detail': (Adjudicator, 'source_adjudicator'),
            'api-team-detail': (Team, 'source_team'),
        }

        def get_url_options(self, value, format):
            for view_name, (model, field) in self.models.items():
                if getattr(value, field) is not None:
                    return self.get_url(
                        getattr(getattr(value, field), model.__name__.lower()),
                        view_name, self.context['request'], format)

    class DebateHyperlinkedRelatedField(fields.RoundHyperlinkedRelatedField):
        def lookup_kwargs(self):
            return {self.tournament_field: self.context['tournament']}

    url = fields.AdjudicatorFeedbackIdentityField(view_name='api-feedback-detail')
    adjudicator = fields.TournamentHyperlinkedRelatedField(view_name='api-adjudicator-detail', queryset=Adjudicator.objects)
    source = SubmitterSourceField(source='*')
    participant_submitter = fields.ParticipantSourceField(allow_null=True, required=False)
    debate = DebateHyperlinkedRelatedField(view_name='api-pairing-detail', queryset=Debate.objects, lookup_url_kwarg='debate_pk')
    answers = AdjAnswerSerializer(many=True, required=False)

    class Meta:
        model = AdjudicatorFeedback
        exclude = ('source_adjudicator', 'source_team')
        read_only_fields = ('timestamp', 'version',
            'submitter_type', 'participant_submitter', 'submitter',
            'confirmer', 'confirm_timestamp', 'ip_address', 'private_url')

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            fields.pop('ip_address')
            fields.pop('ignored')

        return fields

    def validate(self, data):
        source = data.pop('source')
        debate = data.pop('debate')

        source_type = 'from_team' if isinstance(source, Team) else 'from_adj'
        answers = data.get('answers', [])
        if not is_staff(self.context):
            required_questions = AdjudicatorFeedbackQuestion.objects.filter(tournament=self.context['tournament'], required=True, **{source_type: True})

            if len(set(required_questions) - set(a['question'] for a in answers)) > 0:
                raise serializers.ValidationError("Answer to required question is missing")

        # Test answers for correct source
        for answer in answers:
            if not getattr(answer['question'], source_type, False):
                raise serializers.ValidationError("Question is not permitted from source.")

        # Test participants in debate
        if not data['adjudicator'].debateadjudicator_set.filter(debate=debate).exists():
            raise serializers.ValidationError("Target is not in debate")

        # Also move the source field into participant_specific fields
        participant = self.context['participant_requester']
        source_type = type(source)
        type_name = source_type.__name__.lower()
        if participant and getattr(participant, type_name, None) != source:
            raise PermissionDenied("Participant may only submit feedback from themselves")
        related_field = getattr(source, 'debate%s_set' % type_name)
        try:
            data['source_%s' % type_name] = related_field.get(debate=debate)
        except related_field.model.DoesNotExist:
            raise serializers.ValidationError("Source is not in debate")

        # Feedback from elimination rounds doesn't count towards scores unless un-ignored
        data.setdefault('ignored', debate.round.is_break_round)

        return super().validate(data)

    def get_submitter_fields(self):
        participant = self.context['participant_requester']
        request = self.context['request']
        return {
            'participant_submitter': request.auth if participant else None,
            'submitter': request.user,
            'submitter_type': Submission.Submitter.PUBLIC if participant else Submission.Submitter.TABROOM,
            'ip_address': get_ip_address(request),
        }

    @transaction.atomic
    def create(self, validated_data):
        answers = validated_data.pop('answers', [])

        validated_data.update(self.get_submitter_fields())
        if validated_data.get('confirmed', False):
            validated_data['confirmer'] = self.context['request'].user
            validated_data['confirm_timestamp'] = timezone.now()

        feedback = super().create(validated_data)

        # Create answers
        save_related(AdjAnswerSerializer, answers, self.context, {'content_object': feedback})

        return feedback

    def update(self, instance, validated_data):
        if validated_data.get('confirmed', False) and not instance.confirmed:
            validated_data['confirmer'] = self.context['request'].user
            validated_data['confirm_timestamp'] = timezone.now()

        instance.confirmed = validated_data['confirmed']
        instance.ignored = validated_data['ignored']
        return super().update(instance, validated_data)


class BallotSerializer(serializers.ModelSerializer):

    class ResultSerializer(serializers.Serializer):
        class SheetSerializer(serializers.Serializer):

            class TeamResultSerializer(serializers.Serializer):
                side = fields.SideChoiceField(required=False)
                points = serializers.IntegerField(required=False)
                win = serializers.BooleanField(required=False)
                score = serializers.FloatField(required=False, allow_null=True)

                team = fields.TournamentHyperlinkedRelatedField(
                    view_name='api-team-detail',
                    queryset=Team.objects,
                )

                class SpeechSerializer(serializers.Serializer):
                    class CriteriaSerializer(serializers.Serializer):
                        criterion = fields.TournamentHyperlinkedRelatedField(
                            view_name='api-score-criteria-detail',
                            queryset=ScoreCriterion.objects,
                        )
                        score = serializers.FloatField()

                    ghost = serializers.BooleanField(required=False, help_text=SpeakerScore._meta.get_field('ghost').help_text)
                    score = serializers.FloatField()
                    rank = serializers.IntegerField(required=False)

                    speaker = fields.TournamentHyperlinkedRelatedField(
                        view_name='api-speaker-detail',
                        queryset=Speaker.objects,
                        tournament_field='team__tournament',
                    )

                    criteria = CriteriaSerializer(required=False, many=True)

                    def save(self, **kwargs):
                        """Requires `result`, `side`, `seq`, and `adjudicator` as extra"""
                        result = kwargs['result']
                        speaker_args = [kwargs['side'], kwargs['seq']]

                        result.set_speaker(*speaker_args, self.validated_data['speaker'])
                        if self.validated_data.get('ghost', False):
                            result.set_ghost(*speaker_args, True)

                        if kwargs.get('adjudicator') is not None:
                            speaker_args.insert(0, kwargs['adjudicator'])
                        result.set_score(*speaker_args, self.validated_data['score'])
                        if kwargs.get('rank') is not None:
                            result.set_speaker_rank(*speaker_args, self.validated_data['rank'])
                        for criterion_score in self.validated_data.get('criteria', []):
                            result.set_criterion_score(*speaker_args, criterion_score.criterion, criterion_score.score)

                        return result

                speeches = SpeechSerializer(many=True, required=False)

                def validate(self, data):
                    # Make sure the score is the sum of the speech scores
                    score = data.get('score', None)
                    speeches = data.get('speeches', [])
                    if len(speeches) == 0:
                        if score is not None:
                            raise serializers.ValidationError("Speeches are required to assign scores.")
                    elif score is not None and score != sum(speech['score'] for speech in speeches):
                        raise serializers.ValidationError("Score must be the sum of speech scores.")

                    # Speakers must be in correct team
                    team = data.get('team', None)
                    speakers_team = set(s['speaker'].team_id for s in speeches)
                    if team is None or len(speakers_team) > 1 or (len(speakers_team) == 1 and team.id not in speakers_team):
                        raise serializers.ValidationError("Speakers must be in their team.")
                    return data

                def validate_speeches(self, data):
                    tournament = self.context['tournament']
                    for seq, speech in enumerate(data, 1):
                        for criterion_score in speech.get('criteria', []):
                            criterion = criterion_score['criterion']
                            if not criterion.applies_to_position(seq, tournament.reply_position):
                                raise serializers.ValidationError(
                                    "Score criterion %(criterion)s does not apply to speech position %(position)d." % {
                                        'criterion': criterion.name,
                                        'position': seq,
                                    },
                                )
                    return data

                def save(self, **kwargs):
                    result = kwargs['result']
                    side = self.validated_data.get('side', kwargs['seq'])

                    if result.scoresheet_class.uses_declared_winners and self.validated_data.get('win', False):
                        args = [side]
                        if kwargs.get('adjudicator') is not None and not result.ballotsub.single_adj:
                            args.insert(0, kwargs.get('adjudicator'))
                        result.add_winner(*args)

                    for i, speech in enumerate(self.validated_data.get('speeches', []), 1):
                        save_related(self.SpeechSerializer, speech, self.context, {
                            'result': result,
                            'side': side,
                            'seq': i,
                            'adjudicator': kwargs.get('adjudicator'),
                        })
                    return result

            teams = TeamResultSerializer(many=True)
            adjudicator = fields.TournamentHyperlinkedRelatedField(
                view_name='api-adjudicator-detail',
                queryset=Adjudicator.objects,
                required=False, allow_null=True,
            )

            def validate_adjudicator(self, value):
                # Make sure adj is in debate
                if value and not self.context.get('debate').debateadjudicator_set.filter(adjudicator=value).exists():
                    raise serializers.ValidationError('Adjudicator must be in debate')
                return value

            def validate_teams(self, value):
                # Teams in their proper positions - this also checks having proper and consistent sides
                debate = self.context.get('debate')
                if len(value) != debate.debateteam_set.count():
                    raise serializers.ValidationError('Incorrect number of teams')
                for i, team in enumerate(value):
                    if debate.get_team(i) != team['team']:
                        raise serializers.ValidationError('Inconsistent team')
                return value

            def save(self, **kwargs):
                adjudicator = self.validated_data.get('adjudicator') if kwargs['result'].is_voting else None
                for i, team in enumerate(self.validated_data.get('teams', [])):
                    save_related(self.TeamResultSerializer, team, self.context, {
                        'result': kwargs['result'],
                        'adjudicator': adjudicator,
                        'seq': i,
                    })
                return kwargs['result']

        sheets = SheetSerializer(many=True, required=True)

        def validate(self, data):
            # Make sure the speaker order is the same between adjs
            # There must be at least one sheet
            if len(data.get('sheets', [])) == 0:
                raise serializers.ValidationError('Must have at least one sheet')
            speaker_order = [s['speaker'] for t in data['sheets'][0]['teams'] for s in t.get('speeches', [])]
            for sheet in data['sheets']:
                speeches = [s['speaker'] for t in sheet.get('teams', []) for s in t.get('speeches', [])]
                for i, speech in enumerate(speeches):
                    if speech != speaker_order[i]:
                        raise serializers.ValidationError('Inconsistant speaker order')
            return data

        def create(self, validated_data):
            result = DebateResult(validated_data['ballot'], tournament=self.context.get('tournament'))

            for sheet in validated_data['sheets']:
                save_related(self.SheetSerializer, sheet, self.context, {'result': result})

            try:
                result.save()
            except ResultError as e:
                raise serializers.ValidationError(str(e))

            return result

    class VetoSerializer(serializers.ModelSerializer):
        team = fields.TournamentHyperlinkedRelatedField(
            source='debate_team.team', view_name='api-team-detail', queryset=Team.objects)
        motion = fields.TournamentHyperlinkedRelatedField(view_name='api-motion-detail', queryset=Motion.objects)

        class Meta:
            model = DebateTeamMotionPreference
            exclude = ('id', 'ballot_submission', 'preference', 'debate_team')

        def create(self, validated_data):
            team = validated_data.pop('debate_team').pop('team')
            try:
                validated_data['debate_team'] = DebateTeam.objects.get(debate=self.context['debate'], team=team)
            except (DebateTeam.DoesNotExist, DebateTeam.MultipleObjectsReturned):
                raise serializers.ValidationError('Team is not in debate')
            return super().create(validated_data)

    result = ResultSerializer(source='result.get_result_info')
    motion = fields.TournamentHyperlinkedRelatedField(view_name='api-motion-detail', required=False, queryset=Motion.objects)
    url = fields.DebateHyperlinkedIdentityField(view_name='api-ballot-detail')
    participant_submitter = fields.ParticipantSourceField(allow_null=True, required=False)
    vetos = VetoSerializer(many=True, source='debateteammotionpreference_set', required=False, allow_null=True)

    class Meta:
        model = BallotSubmission
        exclude = ('debate',)
        read_only_fields = ('timestamp', 'version',
            'submitter_type', 'submitter', 'participant_submitter',
            'confirmer', 'confirm_timestamp', 'ip_address', 'private_url')

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            fields.pop('ip_address')

        return fields

    def validate_confirmed(self, value):
        user = self.context['request'].user
        permission = Permission.ADD_BALLOTSUBMISSIONS if self.instance is None else Permission.EDIT_BALLOTSUBMISSIONS
        if value and (self.context.get('participant_requester') or not user or
                      not has_permission(user, permission, self.context['tournament'])):
            raise PermissionDenied("Public cannot confirm ballot")
        return value

    def get_submitter_fields(self):
        participant = self.context['participant_requester']
        request = self.context['request']
        if participant is not None and not self.context['debate'].debateadjudicator_set.filter(adjudicator_id=participant.id).exists():
            raise PermissionDenied('Authenticated adjudicator is not in debate')
        user = request.user if request.user and request.user.is_authenticated else None
        tabroom = participant is None and user is not None and has_permission(
            user, Permission.ADD_BALLOTSUBMISSIONS, self.context['tournament'],
        )
        return {
            'participant_submitter': participant,
            'submitter': user,
            'submitter_type': Submission.Submitter.TABROOM if tabroom else Submission.Submitter.PUBLIC,
            'ip_address': get_ip_address(request),
        }

    @transaction.atomic
    def create(self, validated_data):
        result_data = validated_data.pop('result').pop('get_result_info')
        veto_data = validated_data.pop('debateteammotionpreference_set', None)
        tournament = self.context['tournament']
        debate = self.context['debate']
        individual_ballots = tournament.pref('individual_ballots')
        auto_confirm = tournament.pref('disable_ballot_confirms')

        validated_data.update(self.get_submitter_fields())
        participant = validated_data['participant_submitter']
        sheets = result_data['sheets']

        stage = 'elim' if self.context['round'].stage == Round.Stage.ELIMINATION else 'prelim'
        if tournament.pref('ballots_per_debate_' + stage) == 'per-adj':
            debateadj_count = debate.debateadjudicator_set.exclude(type=DebateAdjudicator.TYPE_TRAINEE).count()
            if debateadj_count > 1 or (individual_ballots and participant is not None):
                if len(sheets) == 1:
                    validated_data['single_adj'] = True
                elif validated_data.get('single_adj', False):
                    raise serializers.ValidationError({'single_adj': 'Single-adjudicator ballots can only have one scoresheet'})
                elif len(sheets) != debateadj_count:
                    raise serializers.ValidationError({
                        'result': 'Voting ballots must either have one scoresheet or ballots from all voting adjudicators',
                    })
        else:
            if len(sheets) > 1:
                raise serializers.ValidationError({'result': 'Consensus ballots can only have one scoresheet'})
            if not auto_confirm or validated_data['submitter_type'] == Submission.Submitter.PUBLIC:
                validated_data['single_adj'] = individual_ballots

        if validated_data.get('single_adj', False):
            submitter = sheets[0].get('adjudicator') or participant
            if participant is not None and submitter != participant:
                raise PermissionDenied('Cannot submit single-adjudicator ballot for someone else')
            validated_data['participant_submitter'] = submitter

        if auto_confirm:
            lock_debate_for_confirmation(debate)
            validated_data['confirmed'] = not validated_data.get('single_adj', False) and not validated_data.get('discarded', False)

        if validated_data.get('confirmed', False):
            validated_data['confirmer'] = validated_data['submitter']
            validated_data['confirm_timestamp'] = timezone.now()

        ballot = super().create(validated_data)

        save_related(self.ResultSerializer, result_data, self.context, {'ballot': ballot})

        if veto_data:
            save_related(self.VetoSerializer, veto_data, self.context, {'ballot_submission': ballot, 'preference': 3})

        if auto_confirm and not ballot.discarded:
            if ballot.confirmed:
                debate.result_status = Debate.STATUS_CONFIRMED
                debate.save(update_fields=['result_status'])
            elif individual_ballots and ballot.single_adj:
                if debate.result_status == Debate.STATUS_NONE:
                    debate.result_status = Debate.STATUS_DRAFT
                    debate.save(update_fields=['result_status'])
                merge_and_confirm_individual_ballots(ballot, tournament)

        return ballot

    def update(self, instance, validated_data):
        if validated_data.get('confirmed') and not instance.confirmed:
            instance.confirmer = self.context['request'].user
            instance.confirm_timestamp = timezone.now()

        instance.confirmed = validated_data.get('confirmed', instance.confirmed)
        instance.discarded = validated_data.get('discarded', instance.discarded)
        instance.save()
        return instance


class UpdateBallotSerializer(serializers.ModelSerializer):
    """Unused, just for OpenAPI with BallotSerializer.update()"""
    class Meta:
        model = BallotSubmission
        fields = ('confirmed', 'discarded')


class PreformedPanelSerializer(serializers.ModelSerializer):
    url = fields.RoundHyperlinkedIdentityField(view_name='api-preformedpanel-detail', lookup_url_kwarg='debate_pk')
    adjudicators = DebateAdjudicatorSerializer(required=False, allow_null=True)

    class Meta:
        model = PreformedPanel
        exclude = ('round',)

    def create(self, validated_data):
        adjs_data = validated_data.pop('adjudicators', None)

        validated_data['round'] = self.context['round']
        debate = super().create(validated_data)

        if adjs_data is not None:
            save_related(DebateAdjudicatorSerializer, adjs_data, self.context, {'debate': debate})

        return debate

    def update(self, instance, validated_data):
        if validated_data.get('adjudicators', None) is not None:
            save_related(DebateAdjudicatorSerializer, validated_data.pop('adjudicators'), self.context, {'debate': instance})

        return super().update(instance, validated_data)


class SpeakerRoundScoresSerializer(serializers.ModelSerializer):
    class RoundScoresSerializer(serializers.ModelSerializer):
        class RoundSpeechSerializer(serializers.ModelSerializer):
            ballot_url = fields.DebateHyperlinkedRelatedField(view_name='api-ballot-detail', source='ballot_submission', queryset=BallotSubmission.objects, allow_null=True)

            class Meta:
                model = SpeakerScore
                fields = ('score', 'position', 'ghost', 'rank', 'ballot_url')

        round = fields.TournamentHyperlinkedRelatedField(view_name='api-round-detail', source='debate.round',
            lookup_field='seq', lookup_url_kwarg='round_seq',
            queryset=Round.objects)

        speeches = RoundSpeechSerializer(many=True, source="scores")

        class Meta:
            model = DebateTeam
            fields = ('round', 'speeches')

    speaker = fields.TournamentHyperlinkedIdentityField(tournament_field='team__tournament', view_name='api-speaker-detail')
    rounds = RoundScoresSerializer(many=True, source="debateteams")

    class Meta:
        model = Speaker
        fields = ('speaker', 'rounds')


class TeamRoundScoresSerializer(serializers.ModelSerializer):

    class ScoreSerializer(serializers.ModelSerializer):
        round = fields.TournamentHyperlinkedRelatedField(view_name='api-round-detail', source='debate.round',
            lookup_field='seq', lookup_url_kwarg='round_seq',
            queryset=Round.objects)

        ballot_url = fields.DebateHyperlinkedRelatedField(view_name='api-ballot-detail', source='ballot.ballot_submission', queryset=BallotSubmission.objects, allow_null=True)
        points = serializers.IntegerField(source='ballot.points')
        score = serializers.FloatField(source='ballot.score')
        has_ghost = serializers.BooleanField(source='ballot.has_ghost')
        win = serializers.BooleanField(source='ballot.win')
        side = fields.SideChoiceField(read_only=True)

        class Meta:
            model = TeamScore
            fields = ('round', 'ballot_url', 'points', 'score', 'has_ghost', 'win', 'side')

    team = fields.TournamentHyperlinkedIdentityField(view_name='api-team-detail')
    rounds = ScoreSerializer(many=True, source="debateteam_set")

    class Meta:
        model = Team
        fields = ('team', 'rounds')


class TeamCurrentStandingsSerializer(TeamRoundScoresSerializer):
    """Like TeamRoundScoresSerializer but scoped to public current standings:
    no speak data, adds side, intended for rounds filtered to past non-silent
    prelim rounds by the view."""

    class RoundResultSerializer(TeamRoundScoresSerializer.ScoreSerializer):

        class Meta(TeamRoundScoresSerializer.ScoreSerializer.Meta):
            fields = ('round', 'ballot_url', 'side', 'points', 'win')

    rounds = RoundResultSerializer(many=True, source="debateteam_set")


class UserSerializer(serializers.ModelSerializer):

    class TournamentPermissionsSerializer(serializers.Serializer):
        class GroupLinkField(fields.TournamentHyperlinkedRelatedField):
            def get_object(self, view_name, view_args, view_kwargs):
                return self.queryset.select_related('tournament').get(
                    pk=view_kwargs[self.lookup_url_kwarg], tournament__slug=view_kwargs['tournament_slug'],
                )

        tournament = serializers.HyperlinkedRelatedField(
            view_name='api-tournament-detail', lookup_field='slug', lookup_url_kwarg='tournament_slug', queryset=Tournament.objects,
        )
        groups = GroupLinkField(many=True, view_name='api-group-detail', queryset=Group.objects, default=[])
        permissions = serializers.ListField(child=serializers.ChoiceField(choices=Permission.choices), required=False)

        def to_representation(self, tournament):
            return super().to_representation({
                'tournament': tournament,
                'groups': getattr(tournament, 'groups', []),
                'permissions': tournament.permissions,
            })

        def validate(self, attrs):
            tournament = attrs.get('tournament')
            if tournament is not None and any(group.tournament_id != tournament.pk for group in attrs.get('groups', [])):
                raise serializers.ValidationError({'groups': 'Group must be within the specified tournament'})
            return attrs

    url = serializers.HyperlinkedIdentityField(view_name='api-user-detail')
    tournaments = TournamentPermissionsSerializer(many=True, required=False)

    class Meta:
        model = get_user_model()
        fields = ('id', 'url', 'username', 'password', 'is_superuser', 'is_staff', 'email', 'is_active', 'date_joined', 'last_login', 'tournaments')
        read_only_fields = ('date_joined', 'last_login')
        extra_kwargs = {
            'password': {'write_only': True},
        }

    def validate_tournaments(self, tournaments):
        if self.instance is not None:
            raise serializers.ValidationError('Tournament assignments can only be included when creating a user.')
        return tournaments

    @transaction.atomic
    def create(self, validated_data):
        tournaments = validated_data.pop('tournaments', [])
        user = self.Meta.model(**validated_data)
        user.set_password(validated_data['password'])
        user.save()

        groups = {group for assignment in tournaments for group in assignment['groups']}
        permissions = {(assignment['tournament'], permission) for assignment in tournaments for permission in assignment.get('permissions', [])}
        Membership.objects.bulk_create([Membership(user=user, group=group) for group in groups])
        UserPermission.objects.bulk_create([
            UserPermission(user=user, permission=permission, tournament=tournament) for tournament, permission in permissions
        ])
        user.tournaments = get_permissions(user)

        return user


class GroupSerializer(serializers.ModelSerializer):
    url = fields.TournamentHyperlinkedIdentityField(view_name='api-group-detail')

    class Meta:
        model = Group
        exclude = ('tournament',)


class ScoreCriterionSerializer(serializers.ModelSerializer):
    url = fields.TournamentHyperlinkedIdentityField(view_name='api-score-criteria-detail')

    class Meta:
        model = ScoreCriterion
        exclude = ('tournament',)


class ParticipantIdentificationSerializer(serializers.ModelSerializer):
    class ParticipantIdField(fields.BaseSourceField):
        field_source_name = 'pk'
        models = {
            'api-speaker-detail': (Speaker, 'pk'),
            'api-adjudicator-detail': (Adjudicator, 'pk'),
        }

    url = ParticipantIdField()

    class Meta:
        model = Person
        fields = '__all__'


class ParticipantWebPushDeviceSerializer(WebPushDeviceSerializer):
    """
    Serializer for TabbycatWebPushDevice that extends the base WebPushDeviceSerializer
    to include participant and language fields.
    """
    class ParticipantIdField(fields.BaseSourceField):
        field_source_name = 'participant'
        models = {
            'api-speaker-detail': (Speaker, 'pk'),
            'api-adjudicator-detail': (Adjudicator, 'pk'),
        }

    participant = ParticipantIdField(required=False, allow_null=True)
    language = serializers.ChoiceField(
        choices=settings.LANGUAGES,
        allow_blank=True,
        help_text="The language code (e.g., 'en', 'es', 'fr') for the participant",
    )

    class Meta(WebPushDeviceSerializer.Meta):
        model = ParticipantWebPushDevice
        fields = WebPushDeviceSerializer.Meta.fields + ('participant', 'language')
        extra_kwargs = WebPushDeviceSerializer.Meta.extra_kwargs.copy()

    def get_fields(self):
        fields = super().get_fields()
        if not is_staff(self.context):
            fields.pop('participant')

        return fields

    def create(self, validated_data):
        if not validated_data.get('participant') and getattr(self.context['request'].user, 'is_anonymous', True):
            validated_data['participant'] = self.context['request'].auth
        if not validated_data.get('language'):
            validated_data['language'] = 'en'

        return super().create(validated_data)
