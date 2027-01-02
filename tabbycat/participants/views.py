import json
import logging
from itertools import groupby
from operator import itemgetter

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Count, Max, Prefetch, Q
from django.db.models.functions import Coalesce
from django.forms import HiddenInput
from django.http import HttpResponseRedirect, JsonResponse
from django.utils.html import escape
from django.utils.translation import gettext as _, gettext_lazy, ngettext
from django.views.generic.base import View
from django.views.generic.edit import FormView

from actionlog.mixins import LogActionMixin
from actionlog.models import ActionLogEntry
from adjallocation.models import DebateAdjudicator
from adjfeedback.progress import FeedbackProgressForAdjudicator, FeedbackProgressForTeam
from draw.models import DebateTeam
from motions.models import RoundMotion
from notifications.models import BulkNotification
from notifications.views import TournamentTemplateEmailCreateView
from options.utils import use_team_code_names
from registration.forms import AdminSpeakerForm
from tournaments.mixins import (PublicTournamentPageMixin,
                                SingleObjectFromTournamentMixin, TournamentMixin)
from tournaments.models import Round
from users.permissions import has_permission, Permission
from utils.misc import redirect_tournament, reverse_tournament
from utils.mixins import AdministratorMixin, AssistantMixin
from utils.tables import TabbycatTableBuilder
from utils.views import ModelFormSetView, VueTableTemplateView

from .forms import ConfirmSpeakerDeletionForm
from .models import Adjudicator, Institution, Person, Speaker, SpeakerCategory, Team
from .serializers import SpeakerSerializer
from .tables import AdjudicatorDebateTable, TeamDebateTable

logger = logging.getLogger(__name__)


# ==============================================================================
# Lists of things
# ==============================================================================

class BaseParticipantsListView(TournamentMixin, VueTableTemplateView):

    page_title = gettext_lazy("Participants")
    page_emoji = '🚌'

    def get_tables(self):
        adjudicators = self.tournament.adjudicator_set.select_related('institution')
        adjs_table = TabbycatTableBuilder(view=self, title=_("Adjudicators"), sort_key="name", admin=self.admin)
        adjs_table.add_adjudicator_columns(adjudicators)

        speakers = Speaker.objects.filter(team__tournament=self.tournament).select_related(
                'team', 'team__institution').prefetch_related('team__speaker_set', 'categories')
        if use_team_code_names(self.tournament, self.admin, user=self.request.user):
            speakers = speakers.order_by('team__code_name')
        else:
            speakers = speakers.order_by('team__short_name')
        speakers_table = TabbycatTableBuilder(view=self, title=_("Speakers"),
                sort_key="team", admin=self.admin)
        speakers_table.add_speaker_columns(speakers)
        speakers_table.add_team_columns([speaker.team for speaker in speakers])

        return [adjs_table, speakers_table]

    def get_context_data(self, **kwargs):
        # These are used to choose the nav display
        kwargs['email_sent'] = BulkNotification.objects.filter(
            tournament=self.tournament, event=BulkNotification.EventType.TEAM_REG).exists()
        return super().get_context_data(**kwargs)


class AdminParticipantsListView(AdministratorMixin, BaseParticipantsListView):
    view_permission = Permission.VIEW_PARTICIPANTS
    template_name = 'participants_list.html'
    admin = True


class AssistantParticipantsListView(AssistantMixin, BaseParticipantsListView):
    admin = True


class PublicParticipantsListView(PublicTournamentPageMixin, BaseParticipantsListView):
    public_page_preference = 'public_participants'
    admin = False
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT


class BaseInstitutionsListView(TournamentMixin, VueTableTemplateView):

    page_title = gettext_lazy("Institutions")
    page_emoji = '🏫'

    def get_table(self):
        adj_filter = Q(adjudicator__tournament=self.tournament)
        if not (self.admin and has_permission(self.request.user, Permission.VIEW_ANONYMOUS, self.tournament)):
            adj_filter &= Q(adjudicator__anonymous=False)

        institutions = Institution.objects.select_related('region').filter(
            Q(team__tournament=self.tournament) | adj_filter,
        ).annotate(
            nteams=Count('team', distinct=True, filter=Q(
                team__tournament=self.tournament)),
            nadjs=Count('adjudicator', filter=adj_filter & Q(adjudicator__independent=False), distinct=True),
            nias=Count('adjudicator', filter=adj_filter & Q(adjudicator__independent=True), distinct=True),
        ).distinct()

        table = TabbycatTableBuilder(view=self, sort_key='code')
        table.add_column({'key': 'code', 'title': _("Code")}, [escape(i.code) for i in institutions])
        table.add_column({'key': 'name', 'title': _("Full name")}, [escape(i.name) for i in institutions])
        if any(i.region is not None for i in institutions):
            table.add_column({'key': 'region', 'title': _("Region")},
                [escape(i.region.name) if i.region else "—" for i in institutions])
        table.add_column({'key': 'nteams', 'title': _("Teams"), 'tooltip': _("Number of teams")},
            [i.nteams for i in institutions])
        table.add_column({'key': 'nadjs', 'title': _("Adjs"),
            'tooltip': _("Number of adjudicators, excluding independents")},
            [i.nadjs for i in institutions])
        table.add_column({'key': 'nadjs', 'title': _("IAs"),
            'tooltip': _("Number of independent adjudicators")},
            [i.nias for i in institutions])
        return table


class AdminInstitutionsListView(AdministratorMixin, BaseInstitutionsListView):
    view_permission = Permission.VIEW_INSTITUTIONS
    template_name = 'participants_list.html'
    admin = True


class AssistantInstitutionsListView(AssistantMixin, BaseInstitutionsListView):
    admin = True


class PublicInstitutionsListView(PublicTournamentPageMixin, BaseInstitutionsListView):
    public_page_preference = 'public_institutions_list'
    admin = False
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT


class InstitutionGenderDiversityView(AdministratorMixin, TournamentMixin, VueTableTemplateView):
    """View showing gender breakdown of speakers and adjudicators by institution."""

    page_title = gettext_lazy("Institution Gender Diversity")
    page_emoji = '📊'
    template_name = 'participants_list.html'
    view_permission = Permission.VIEW_PARTICIPANT_GENDER

    def get_context_data(self, **kwargs):
        kwargs['gender_diversity_nav'] = True
        return super().get_context_data(**kwargs)

    def get_table(self):
        tournament = self.tournament
        gender_choices = dict(Person.GENDER_CHOICES) | {'': _("N/A")}

        # Get institutions with participants in this tournament
        institutions = Institution.objects.filter(
            Q(team__tournament=tournament) | Q(adjudicator__tournament=tournament, adjudicator__independent=False),
        ).distinct().order_by('code')

        speakers = {k: list(v) for k, v in groupby(Speaker.objects.filter(
            team__tournament=tournament,
        ).values('team__institution', 'gender').annotate(
            count=Count('id'),
        ).order_by('team__institution'), key=lambda x: x['team__institution'])}
        adjudicators = {k: list(v) for k, v in groupby(Adjudicator.objects.filter(tournament=tournament, independent=False).values('institution', 'gender').annotate(
            count=Count('id'),
        ).order_by('institution'), key=lambda x: x['institution'])}

        table = TabbycatTableBuilder(view=self, sort_key='institution')

        table.add_column(
            {'key': 'institution', 'title': _("Institution")},
            [escape(inst.name) for inst in institutions],
        )
        for gender, label in gender_choices.items():
            table.add_column(
                {'key': f'speaker_{gender}', 'title': _("Speakers (%(gender)s)") % {'gender': label}},
                [next((s['count'] for s in speakers.get(inst.id, []) if s['gender'] == gender), 0) for inst in institutions],
            )
        for gender, label in gender_choices.items():
            table.add_column(
                {'key': f'adjudicator_{gender}', 'title': _("Adjudicators (%(gender)s)") % {'gender': label}},
                [next((s['count'] for s in adjudicators.get(inst.id, []) if s['gender'] == gender), 0) for inst in institutions],
            )

        return table


class BaseCodeNamesListView(TournamentMixin, VueTableTemplateView):

    page_title = gettext_lazy("Code Names")
    page_emoji = '🕵'

    def get_table(self):
        t = self.tournament
        teams = t.team_set.select_related('institution').prefetch_related('speaker_set')
        table = TabbycatTableBuilder(view=self, sort_key='code_name')
        table.add_column(
            {'key': 'code_name', 'title': _("Code name")},
            [{'text': escape(t.code_name) or "—"} for t in teams],
        )
        table.add_team_columns(teams)
        return table


class AdminCodeNamesListView(AdministratorMixin, BaseCodeNamesListView):
    template_name = 'participants_list.html'
    view_permission = Permission.VIEW_DECODED_TEAMS


class AssistantCodeNamesListView(AssistantMixin, BaseCodeNamesListView):
    pass


# ==============================================================================
# Email page
# ==============================================================================

class EmailTeamRegistrationView(TournamentTemplateEmailCreateView):
    page_subtitle = _("Team Registration")

    event = BulkNotification.EventType.TEAM_REG
    subject_template = 'team_email_subject'
    message_template = 'team_email_message'

    tournament_redirect_pattern_name = 'participants-list'
    template_variables = TournamentTemplateEmailCreateView.template_variables + [
        ("SHORT", gettext_lazy("recipient team short name")),
        ("LONG", gettext_lazy("recipient team long name")),
        ("CODE", gettext_lazy("recipient team code name")),
        ("EMOJI", gettext_lazy("recipient team emoji")),
        ("BREAK", gettext_lazy("break categories the recipient team is in")),
        ("SPEAKERS", gettext_lazy("list of speakers in the recipient team")),
        ("INSTITUTION", gettext_lazy("recipient team institution name")),
    ]

    def get_queryset(self):
        return Speaker.objects.filter(team__tournament=self.tournament).select_related('team').prefetch_related('team__speaker_set')

    def get_table(self):
        table = super().get_table()

        table.add_team_columns([s.team for s in self.get_queryset()])
        return table


# ==============================================================================
# Team and adjudicator record pages
# ==============================================================================

class BaseRecordView(SingleObjectFromTournamentMixin, VueTableTemplateView):

    allow_null_tournament = True

    def get_queryset(self):
        qs = super().get_queryset() if not self.admin else self.model.objects.all_with_unconfirmed.filter(
            Q(tournament=self.tournament) | Q(tournament__isnull=self.allow_null_tournament),
        )
        return qs.select_related('tournament', 'institution__region')

    def use_team_code_names(self):
        return use_team_code_names(self.tournament, self.admin, user=self.request.user)

    @staticmethod
    def released_draw_statuses(obj):
        """Returns the draw statuses in which the team's or adjudicator's
        allocations are released to the public."""
        if isinstance(obj, Team):
            return [Round.Status.RELEASED, Round.Status.TEAMS_RELEASED]
        return [Round.Status.RELEASED]

    @staticmethod
    def allocations_set(obj, admin, tournament):
        model_related = {'Team': 'debateteam_set', 'Adjudicator': 'debateadjudicator_set'}[type(obj).__name__]
        draw_statuses = BaseRecordView.released_draw_statuses(obj)
        try:
            qs = getattr(obj, model_related).filter(
                debate__round__in=tournament.current_rounds).select_related('debate__round')
            if admin:
                qs = qs.prefetch_related(Prefetch('debate__round__roundmotion_set',
                    queryset=RoundMotion.objects.select_related('motion')))
            else:
                qs = qs.filter(debate__round__draw_status__in=draw_statuses).prefetch_related(
                    Prefetch('debate__round__roundmotion_set',
                        queryset=RoundMotion.objects.filter(round__motions_status=Round.MotionsStatus.MOTIONS_RELEASED).select_related('motion')))
            return qs
        except ObjectDoesNotExist:
            return None

    @staticmethod
    def draw_released(obj, tournament, allocations):
        """Returns whether the draw is released to the public for the team or
        adjudicator. Concurrent rounds may have their draws released at
        different times, so this is the case if the draws of all current
        rounds are released, or if the draw of a round in which the team or
        adjudicator has a debate (in `allocations`) is released."""
        draw_statuses = BaseRecordView.released_draw_statuses(obj)

        # Elimination rounds are only current once their draws are created, so
        # after the preliminary rounds, no round is current if no incomplete
        # round has a draw, e.g. before the first elimination draws are created
        # or once all rounds are completed. Then use `current_round` instead.
        rounds = tournament.current_rounds or [r for r in [tournament.current_round] if r is not None]
        if all(r.draw_status in draw_statuses for r in rounds):
            return True
        return any(a.debate.round.draw_status in draw_statuses for a in allocations or [])

    def get_context_data(self, **kwargs):
        allocations = self.allocations_set(self.object, self.admin, self.tournament)
        kwargs['admin_page'] = self.admin
        kwargs['for_admin'] = self.admin
        kwargs['draw_released'] = self.draw_released(self.object, self.tournament, allocations)
        kwargs['use_code_names'] = self.use_team_code_names()
        kwargs[self.model_kwarg] = allocations

        return super().get_context_data(**kwargs)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)


class BaseTeamRecordView(BaseRecordView):

    model = Team
    model_kwarg = 'debateteams'
    template_name = 'team_record.html'

    table_title = _("Results")

    def get_queryset(self):
        return super().get_queryset().prefetch_related('break_categories')

    def get_page_title(self):
        # This has to be in Python so that the emoji can be team-dependent.
        name = self.object.code_name if self.use_team_code_names() else self.object.long_name
        return _("Record for %(name)s") % {'name': name}

    def get_page_emoji(self):
        if self.tournament.pref('show_emoji'):
            return self.object.emoji

    def get_context_data(self, **kwargs):
        kwargs['feedback_progress'] = FeedbackProgressForTeam(self.object, self.tournament)
        return super().get_context_data(**kwargs)

    def get_table(self):
        return TeamDebateTable.get_table(self, self.object)


class BaseAdjudicatorRecordView(BaseRecordView):

    model = Adjudicator
    model_kwarg = 'debateadjudications'
    template_name = 'adjudicator_record.html'
    page_emoji = '⚖'

    table_title = _("Previous Rounds")

    def _get_adj_adj_conflicts(self):
        adjs = []
        for ac in self.object.adjudicatoradjudicatorconflict_source_set.all():
            adjs.append(ac.adjudicator2)
        for ac in self.object.adjudicatoradjudicatorconflict_target_set.all():
            adjs.append(ac.adjudicator1)
        return adjs

    def get_context_data(self, **kwargs):
        kwargs['feedback_progress'] = FeedbackProgressForAdjudicator(self.object, self.tournament)
        kwargs['adjadj_conflicts'] = self._get_adj_adj_conflicts()
        return super().get_context_data(**kwargs)

    def get_table(self):
        return AdjudicatorDebateTable.get_table(self, self.object)


class TeamRecordView(AdministratorMixin, BaseTeamRecordView):
    admin = True
    view_permission = Permission.VIEW_TEAMS

    def get_queryset(self):
        return super().get_queryset().prefetch_related(
            'teaminstitutionconflict_set__institution',
            'adjudicatorteamconflict_set__adjudicator',
            'venue_constraints__category',
            'answers__question',
            'break_categories',
            Prefetch('speaker_set', queryset=Speaker.objects.all().prefetch_related('answers__question', 'categories')),
        )


class AdminCreateSpeakerView(LogActionMixin, AdministratorMixin, TournamentMixin, FormView):
    template_name = 'speaker_create.html'
    action_log_type = ActionLogEntry.ActionType.SPEAKER_CREATE
    edit_permission = Permission.ADD_TEAMS
    form_class = AdminSpeakerForm
    action_log_content_object_attr = 'object'

    def get_team(self):
        if not hasattr(self, '_team'):
            self._team = Team.objects.get(tournament=self.tournament, pk=self.kwargs['pk'])
        return self._team

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['team'] = self.get_team()
        return kwargs

    def get_page_title(self):
        return _("Add Speaker to %(team)s") % {'team': self.get_team().short_name}

    def get_context_data(self, **kwargs):
        kwargs['team'] = self.get_team()
        kwargs['team_record_url'] = reverse_tournament('participants-team-record', self.tournament, kwargs={'pk': self.get_team().pk})
        kwargs['cancel_text'] = _("Cancel and return to team record")
        return super().get_context_data(**kwargs)

    def form_valid(self, form):
        self.object = form.save()
        messages.success(self.request, _("%(name)s was added as a speaker.") % {'name': self.object.name})
        return super().form_valid(form)

    def get_success_url(self):
        return reverse_tournament('participants-team-record', self.tournament, kwargs={'pk': self.get_team().pk})


class AdminDeleteSpeakerView(LogActionMixin, AdministratorMixin, TournamentMixin, FormView):
    template_name = 'speaker_confirm_delete.html'
    action_log_type = ActionLogEntry.ActionType.SPEAKER_DELETE
    edit_permission = Permission.DELETE_SPEAKER
    form_class = ConfirmSpeakerDeletionForm
    action_log_content_object_attr = 'object'

    def get_speaker(self):
        if not hasattr(self, '_speaker'):
            self._speaker = Speaker.objects.select_related('team__tournament').get(
                pk=self.kwargs['speaker_pk'], team__tournament=self.tournament,
            )
        return self._speaker

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['speaker'] = self.get_speaker()
        return kwargs

    def get_page_title(self):
        return _("Delete %(name)s") % {'name': self.get_speaker().name}

    def get_context_data(self, **kwargs):
        kwargs['speaker'] = self.get_speaker()
        kwargs['team'] = self.get_speaker().team
        return super().get_context_data(**kwargs)

    def form_valid(self, form):
        self.object = self.get_speaker()
        team_pk = self.object.team_id
        speaker_name = self.object.name
        self.log_action()
        self.object.delete()
        messages.success(self.request, _("%(name)s was deleted.") % {'name': speaker_name})
        return redirect_tournament('participants-team-record', self.tournament, pk=team_pk)

    def get_success_url(self):
        return reverse_tournament('participants-team-record', self.tournament,
                                  kwargs={'pk': self.get_speaker().team_id})


class AdjudicatorRecordView(AdministratorMixin, BaseAdjudicatorRecordView):
    admin = True
    view_permission = Permission.VIEW_ADJUDICATORS

    def get_queryset(self):
        return super().get_queryset().prefetch_related(
            'adjudicatorinstitutionconflict_set__institution',
            'adjudicatorteamconflict_set__team',
            'venue_constraints__category',
            'answers__question',
        )


class PublicTeamRecordView(PublicTournamentPageMixin, BaseTeamRecordView):
    public_page_preference = 'public_record'
    admin = False


class PublicAdjudicatorRecordView(PublicTournamentPageMixin, BaseAdjudicatorRecordView):
    public_page_preference = 'public_record'
    admin = False


# ==============================================================================
# Speaker categories
# ==============================================================================

class EditSpeakerCategoriesView(LogActionMixin, AdministratorMixin, TournamentMixin, ModelFormSetView):
    # The tournament is included in the form as a hidden input so that
    # uniqueness checks will work. Since this is a superuser form, they can
    # access all tournaments anyway, so tournament forgery wouldn't be a
    # security risk.
    view_permission = Permission.VIEW_SPEAKER_CATEGORIES
    template_name = 'speaker_categories_edit.html'
    formset_model = SpeakerCategory
    action_log_type = ActionLogEntry.ActionType.SPEAKER_CATEGORIES_EDIT

    url_name = 'participants-speaker-categories-edit'
    success_url = 'participants-list'

    def get_formset_factory_kwargs(self):
        return {
            'fields': ('name', 'tournament', 'slug', 'limit', 'public'),
            'extra': 2,
            'widgets': {
                'tournament': HiddenInput,
            },
        }

    def get_formset_queryset(self):
        return self.formset_model.objects.filter(tournament=self.tournament)

    def get_formset_kwargs(self):
        return {
            'initial': [{'tournament': self.tournament}] * 2,
        }

    def prepare_related(self, cat):
        pass

    def formset_valid(self, formset):
        cats = formset.save(commit=False)

        for cat, fields in formset.changed_objects:
            cat.save()

        for i, cat in enumerate(formset.new_objects, start=self.get_formset_queryset().aggregate(m=Coalesce(Max('seq'), 0) + 1)['m']):
            cat.seq = i
            cat.tournament = self.tournament  # Even with the tournament in the form, avoid it being changed
            cat.save()

            self.prepare_related(cat)

        if cats:
            message = ngettext("Saved category: %(list)s",
                "Saved categories: %(list)s",
                len(cats),
            ) % {'list': ", ".join(category.name for category in cats)}
            messages.success(self.request, message)
        else:
            messages.success(self.request, _("No changes were made to the categories."))
        if "add_more" in self.request.POST:
            return redirect_tournament(self.url_name, self.tournament)
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self, *args, **kwargs):
        return reverse_tournament(self.success_url, self.tournament)


class EditSpeakerCategoryEligibilityView(AdministratorMixin, TournamentMixin, VueTableTemplateView):

    # form_class = forms.SpeakerCategoryEligibilityForm
    template_name = 'edit_speaker_eligibility.html'
    page_title = _("Speaker Category Eligibility")
    page_emoji = '🍯'
    edit_permission = Permission.EDIT_SPEAKER_ELIGIBILITY

    def get_table(self):
        table = TabbycatTableBuilder(view=self, sort_key='team')
        speakers = Speaker.objects.filter(team__tournament=self.tournament).select_related(
            'team', 'team__institution').prefetch_related('categories', 'team__speaker_set')
        table.add_speaker_columns(speakers, categories=False)
        table.add_team_columns([speaker.team for speaker in speakers])
        speaker_categories = self.tournament.speakercategory_set.all()

        for sc in speaker_categories:
            table.add_column({'key': escape(sc.name), 'title': escape(sc.name)}, [{
                'component': 'check-cell',
                'checked': True if sc in speaker.categories.all() else False,
                'id': speaker.id,
                'type': sc.id,
            } for speaker in speakers])
        return table

    def get_context_data(self, **kwargs):
        speaker_categories = self.tournament.speakercategory_set.all()
        kwargs["speaker_categories"] = SpeakerSerializer(speaker_categories, many=True).data
        kwargs["speaker_categories_length"] = speaker_categories.count()
        kwargs["save"] = reverse_tournament('participants-speaker-update-eligibility', self.tournament)
        return super().get_context_data(**kwargs)


class UpdateEligibilityEditView(LogActionMixin, AdministratorMixin, TournamentMixin, View):
    action_log_type = ActionLogEntry.ActionType.SPEAKER_ELIGIBILITY_EDIT
    participant_model = Speaker
    participant_tournament_field = 'team__tournament'
    category_model = SpeakerCategory
    many_to_many_field = 'categories'
    edit_permission = Permission.EDIT_SPEAKER_ELIGIBILITY

    def set_category_eligibility(self, participant, category_id, checked):
        many_to_many_model = getattr(participant, self.many_to_many_field)
        marked_eligible = category_id in {c.id for c in many_to_many_model.all()}
        if checked and not marked_eligible:
            many_to_many_model.add(category_id)
        elif not checked and marked_eligible:
            many_to_many_model.remove(category_id)

    def post(self, request, *args, **kwargs):
        try:
            updates = {
                int(participant_id): (int(status['type']), status['checked'])
                for participant_id, status in json.loads(request.body).items()
            }
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
            return JsonResponse({'status': 'false', 'message': _("Invalid eligibility update.")}, status=400)

        try:
            participants = self.participant_model.objects.filter(
                **{self.participant_tournament_field: self.tournament},
            ).prefetch_related(self.many_to_many_field).in_bulk(updates)
            category_ids = {category_id for category_id, _checked in updates.values()}
            categories = self.category_model.objects.filter(tournament=self.tournament, pk__in=category_ids)
            if participants.keys() != updates.keys() or categories.count() != len(category_ids):
                return JsonResponse({
                    'status': 'false', 'message': _("Participants and categories must belong to this tournament."),
                }, status=400)

            for participant_id, (category_id, checked) in updates.items():
                self.set_category_eligibility(participants[participant_id], category_id, checked)
            self.log_action()
        except Exception:
            transaction.set_rollback(True)
            message = "Error handling eligibility updates"
            logger.exception(message)
            return JsonResponse({'status': 'false', 'message': message}, status=500)

        return JsonResponse(json.dumps(True), safe=False)


class InstitutionAdjRuleView(TournamentMixin, AdministratorMixin, VueTableTemplateView):

    page_title = gettext_lazy("Adjudicator Requirement")
    page_emoji = '🔨'
    template_name = 'participants_list.html'
    admin = True

    RULES = {
        'N-1': lambda a, t: a < t - 1,
    }

    def get_table(self):

        rounds = self.tournament.round_set.filter(stage=Round.Stage.PRELIMINARY).exclude(draw_status=Round.Status.NONE)
        institutions = Institution.objects.filter(
            Q(adjudicator__tournament=self.tournament) | Q(team__tournament=self.tournament),
        ).distinct()
        inst_teams = DebateTeam.objects.filter(
            debate__round__stage=Round.Stage.PRELIMINARY,
            team__tournament=self.tournament, team__institution_id__isnull=False,
        ).exclude(
            debate__round__draw_status=Round.Status.NONE,
        ).order_by('team__institution_id').values('debate__round_id', 'team__institution_id').annotate(Count('id'))
        inst_adju = DebateAdjudicator.objects.filter(
            debate__round__stage=Round.Stage.PRELIMINARY,
            adjudicator__tournament=self.tournament, adjudicator__institution_id__isnull=False,
        ).exclude(
            debate__round__draw_status=Round.Status.NONE,
        ).order_by('adjudicator__institution_id').values('debate__round_id', 'adjudicator__institution_id').annotate(Count('id'))

        reg_teams = {r['institution_id']: r['id__count'] for r in Team.objects.values('institution_id').annotate(Count('id'))}
        reg_adjs = {
            r['institution_id']: r['id__count'] for r in Adjudicator.objects.filter(independent=False).values('institution_id').annotate(Count('id'))
        }

        for inst_id, group in groupby(inst_teams, key=itemgetter('team__institution_id')):
            institution = next((i for i in institutions if i.id == inst_id), None)
            for r in group:
                setattr(institution, 'r_%d_teams' % r['debate__round_id'], r['id__count'])
        for inst_id, group in groupby(inst_adju, key=itemgetter('adjudicator__institution_id')):
            institution = next((i for i in institutions if i.id == inst_id), None)
            for r in group:
                setattr(institution, 'r_%d_adjudicators' % r['debate__round_id'], r['id__count'])

        table = TabbycatTableBuilder(
            view=self,
            data=institutions,
            sort_key='code_name',
        )

        table.add_column(
            {'key': 'code_name', 'title': _("Institution")},
            [escape(inst.code) for inst in institutions],
        )

        def create_inst_cell(round_id, inst, teams=0, adju=0):
            teams = getattr(inst, f"r_{round_id}_teams", teams)
            adju = getattr(inst, f"r_{round_id}_adjudicators", adju)

            cell = {'text': f"{teams}/{adju}"}

            if self.RULES['N-1'](adju, teams):
                cell['class'] = 'text-danger'
            return cell

        table.add_column(
            {'key': 'reg', 'title': _("Registered")},
            [create_inst_cell(0, inst, reg_teams[inst.id], reg_adjs[inst.id]) for inst in institutions],
        )

        for round in rounds:
            table.add_column(
                {
                    'key': f'round_{round.id}',
                    'title': round.name,
                },
                [create_inst_cell(round.id, inst) for inst in institutions],
            )

        return table

    def get_context_data(self, **kwargs):
        # These are used to choose the nav display
        kwargs['adj_req_nav'] = True
        return super().get_context_data(**kwargs)
