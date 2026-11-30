import json
import logging

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.forms import HiddenInput, ModelForm
from django.utils.html import escape
from django.utils.translation import gettext as _, ngettext
from django.views.generic import FormView, TemplateView

from actionlog.mixins import LogActionMixin
from actionlog.models import ActionLogEntry
from draw.generator.utils import ispow2
from draw.models import Debate
from participants.models import Team
from participants.views import EditSpeakerCategoriesView, UpdateEligibilityEditView as BaseUpdateEligibilityEditView
from results.models import TeamScore
from tournaments.mixins import PublicTournamentPageMixin, SingleObjectFromTournamentMixin, TournamentMixin
from tournaments.models import Round
from tournaments.utils import get_side_name
from users.permissions import Permission
from utils.misc import reverse_tournament
from utils.mixins import AdministratorMixin
from utils.tables import TabbycatTableBuilder
from utils.views import PostOnlyRedirectView, VueTableTemplateView

from . import forms
from .base import BreakGeneratorError
from .generator import BreakGenerator
from .models import BreakCategory, BreakingTeam
from .serializers import BreakCategorySerializer
from .utils import auto_make_break_rounds, breakcategories_with_counts, get_breaking_teams

logger = logging.getLogger(__name__)


class PublicBreakIndexView(PublicTournamentPageMixin, TemplateView):
    public_page_preference = 'public_results'
    template_name = 'public_break_index.html'
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT


class AdminBreakIndexView(AdministratorMixin, TournamentMixin, TemplateView):
    template_name = 'breaking_index.html'
    view_permission = Permission.VIEW_BREAK_OVERVIEW

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        kwargs['categories'] = breakcategories_with_counts(tournament)
        kwargs['no_teams_eligible'] = not BreakCategory.team_set.through.objects.filter(breakcategory__tournament=tournament).exists()
        kwargs['break_not_generated'] = not BreakingTeam.objects.filter(break_category__tournament=tournament).exists()
        return super().get_context_data(**kwargs)


# ==============================================================================
# Teams
# ==============================================================================

class BaseBreakingTeamsView(SingleObjectFromTournamentMixin, VueTableTemplateView):

    model = BreakCategory
    slug_url_kwarg = 'category'
    page_emoji = '👑'

    def get_standings(self):
        return get_breaking_teams(self.object, prefetch=('speaker_set',))

    def get_table(self):
        self.standings = self.get_standings()
        table = TabbycatTableBuilder(view=self, title=escape(self.object.name), sort_key='Rk')
        table.add_ranking_columns(self.standings)
        table.add_column({'title': _("Break"), 'key': 'break'},
                         [tsi.break_rank for tsi in self.standings])
        table.add_team_columns([tsi.team for tsi in self.standings])
        table.add_metric_columns(self.standings)
        return table

    def get_page_title(self):
        return _("%(category)s Break") % {'category': self.object.name}

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)


class PublicBreakingTeamsView(PublicTournamentPageMixin, BaseBreakingTeamsView):
    public_page_preference = 'public_breaking_teams'
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT

    def get_table(self):
        metrics_to_show = self.tournament.pref('public_break_metrics_to_show')
        self.standings = self.get_standings()

        if metrics_to_show != -1:
            n = max(0, metrics_to_show)
            self.standings.metric_keys = self.standings.metric_keys[:n]
            self.standings._metric_specs = self.standings._metric_specs[:n]

        table = TabbycatTableBuilder(view=self, title=escape(self.object.name), sort_key='Rk')
        table.add_ranking_columns(self.standings)
        table.add_column({'title': _("Break"), 'key': 'break'},
                         [tsi.break_rank for tsi in self.standings])
        table.add_team_columns([tsi.team for tsi in self.standings])
        table.add_metric_columns(self.standings)
        return table


class GenerateBreakMixin:

    def generate_break(self, categories):
        """Generates the break for the given categories. Adds a messages error
        for each category where break generation failed; returns a string
        containing a list of names of categories where breaks were successfully
        generated."""
        successes = []
        for category in categories:
            try:
                BreakGenerator(category).generate()
            except BreakGeneratorError as e:
                messages.error(self.request, _("There was an error generating the break for category "
                    "%(category)s: %(message)s") % {'category': category.name, 'message': str(e)})
            else:
                successes.append(category.name)
        return ", ".join(successes)


class BreakingTeamsFormView(GenerateBreakMixin, LogActionMixin, AdministratorMixin, BaseBreakingTeamsView, FormView):
    # inherit from two views, not best practice but works in this scenario

    form_class = forms.BreakingTeamsForm
    template_name = 'breaking_teams.html'
    action_log_content_object_attr = 'object'
    view_permission = Permission.VIEW_BREAK
    edit_permission = Permission.GENERATE_BREAK

    def get_action_log_type(self):
        if 'save_update_all' in self.request.POST:
            return ActionLogEntry.ActionType.BREAK_UPDATE_ALL
        elif 'save_update_one' in self.request.POST:
            return ActionLogEntry.ActionType.BREAK_UPDATE_ONE
        else:
            return ActionLogEntry.ActionType.BREAK_EDIT_REMARKS

    def get_success_url(self):
        return reverse_tournament('breakqual-teams', self.tournament, kwargs={'category': self.object.slug})

    def get_context_data(self, **kwargs):
        kwargs['generated'] = BreakingTeam.objects.filter(
                break_category__tournament=self.tournament).exists()
        kwargs['category'] = self.object

        # Populate the form here, so we can save it in self.form
        self.form = self.get_form()
        kwargs['form'] = self.form

        return super().get_context_data(**kwargs)

    def get_standings(self):
        return get_breaking_teams(self.object, prefetch=('speaker_set', 'break_categories'),
                rankings=BreakGenerator(self.object).rankings)

    def get_table(self):
        table = super().get_table()  # as for public view, but add some more columns
        table.add_column(
            {'key': 'eligible-for', 'title': _("Eligible for")},
            [", ".join(bc.name for bc in tsi.team.break_categories.all()) for tsi in self.standings],
        )
        table.add_column(
            {'key': 'edit-remark', 'title': _("Edit Remark")},
            [self.form.get_remark_cell(tsi.team) for tsi in self.standings],
        )
        return table

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['category'] = self.object
        return kwargs

    def form_valid(self, form):
        form.save()

        if 'save_update_all' in self.request.POST:
            successes = self.generate_break(self.tournament.breakcategory_set.order_by('-priority'))
            if successes:
                messages.success(self.request, _("Changes to breaking team remarks saved "
                        "and teams break updated for the following break categories: "
                        "%(categories)s.") % {'categories': successes})

        elif 'save_update_one' in self.request.POST:
            successes = self.generate_break([self.object])
            if successes:
                messages.success(self.request, _("Changes to breaking team remarks saved "
                        "and teams break updated for break category %(category)s.") %
                        {'category': self.object.name})

        else:
            messages.success(self.request, _("Changes to breaking team remarks saved."))

        return super().form_valid(form)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().post(request, *args, **kwargs)


class GenerateAllBreaksView(GenerateBreakMixin, LogActionMixin, TournamentMixin, AdministratorMixin, PostOnlyRedirectView):

    action_log_type = ActionLogEntry.ActionType.BREAK_GENERATE_ALL
    tournament_redirect_pattern_name = 'breakqual-teams'
    edit_permission = Permission.GENERATE_BREAK

    def post(self, request, *args, **kwargs):
        BreakingTeam.objects.filter(break_category__tournament=self.tournament).delete()
        tournament = self.tournament

        successes = self.generate_break(tournament.breakcategory_set.order_by('-priority'))
        if successes:
            messages.success(request, _("Teams break generated for the following break categories: "
                "%(categories)s.") % {'categories': successes})

        self.log_action()
        return super().post(request, *args, **kwargs)


# ==============================================================================
# Adjudicators
# ==============================================================================

class BaseBreakingAdjudicatorsView(TournamentMixin, VueTableTemplateView):

    page_title = _("Breaking Adjudicators")
    page_emoji = '🎉'

    def get_table(self):
        table = TabbycatTableBuilder(view=self, sort_key='name')
        table.add_adjudicator_columns(self.tournament.adjudicator_set.filter(breaking=True))
        return table


class AdminBreakingAdjudicatorsView(AdministratorMixin, BaseBreakingAdjudicatorsView):
    template_name = 'breaking_adjs.html'
    view_permission = Permission.VIEW_ADJ_BREAK


class PublicBreakingAdjudicatorsView(PublicTournamentPageMixin, BaseBreakingAdjudicatorsView):
    public_page_preference = 'public_breaking_adjs'
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT


# ==============================================================================
# Eligibility and categories
# ==============================================================================


class BreakCategoryModelForm(ModelForm):
    """Class to handle validating the break size, as can't add validator"""

    def __init__(self, *args, **kwargs):
        self.tournament = kwargs.pop('tournament')
        super().__init__(*args, **kwargs)

    def clean_break_size(self):
        bs = self.cleaned_data['break_size']
        if bs != 0 and self.tournament.pref('teams_in_debate') == 4 and not (
                (bs % 6 == 0 and ispow2(bs // 6)) or (bs >= 4 and ispow2(bs))):
            raise ValidationError(_("Four-team formats require the break size to be either six times or four times a power of two."))
        return bs


class EditBreakCategoriesView(EditSpeakerCategoriesView):
    # The tournament is included in the form as a hidden input so that
    # uniqueness checks will work. Since this is a superuser form, they can
    # access all tournaments anyway, so tournament forgery wouldn't be a
    # security risk.

    template_name = 'break_categories_edit.html'
    formset_model = BreakCategory
    view_permission = Permission.VIEW_BREAK_CATEGORIES
    edit_permission = Permission.EDIT_BREAK_CATEGORIES
    action_log_type = ActionLogEntry.ActionType.BREAK_CATEGORIES_EDIT

    url_name = 'break-categories-edit'
    success_url = 'breakqual-index'

    def get_formset_factory_kwargs(self):
        return {
            'fields': ('name', 'tournament', 'slug', 'break_size', 'is_general', 'priority', 'limit', 'reserve_size'),
            'extra': 2,
            'widgets': {
                'tournament': HiddenInput,
            },
            'form': BreakCategoryModelForm,
        }

    def get_formset_kwargs(self):
        return {
            'initial': [{'tournament': self.tournament}] * 2,
            'form_kwargs': {'tournament': self.tournament},
        }

    def prepare_related(self, cat):
        auto_make_break_rounds(cat, prefix=True)


class EditTeamEligibilityView(AdministratorMixin, TournamentMixin, VueTableTemplateView):

    template_name = 'edit_break_eligibility.html'
    page_title = _("Break Eligibility")
    page_emoji = '🍯'
    view_permission = Permission.VIEW_BREAK_ELIGIBILITY
    edit_permission = Permission.EDIT_BREAK_ELIGIBILITY

    def get_table(self):
        t = self.tournament
        table = TabbycatTableBuilder(view=self, sort_key='team')
        teams = t.team_set.all().select_related(
            'institution').prefetch_related('break_categories', 'speaker_set')
        speaker_categories = t.speakercategory_set.order_by('seq')

        nspeaker_annotations = {}
        for sc in speaker_categories:
            nspeaker_annotations['nspeakers_%s' % sc.slug] = Count(
                'speaker', filter=Q(speaker__categories=sc))
        teams = teams.annotate(**nspeaker_annotations)

        table.add_team_columns(teams)

        break_categories = t.breakcategory_set.order_by('seq')
        for bc in break_categories:
            table.add_column({'title': escape(bc.name), 'key': escape(bc.slug)}, [{
                'component': 'check-cell',
                'checked': True if bc in team.break_categories.all() else False,
                'sort': True if bc in team.break_categories.all() else False,
                'id': team.id,
                'type': bc.id,
            } for team in teams])

        # Provide list of members within speaker categories for convenient entry
        for sc in speaker_categories:
            table.add_column({'title': _('%s Speakers') % escape(sc.name), 'key': escape(sc.name) + "_speakers"}, [{
                'text': getattr(team, 'nspeakers_%s' % sc.slug, 'N/A'),
                'tooltip': ngettext(
                    'Team has %(nspeakers)s speaker with the %(category)s speaker category assigned',
                    'Team has %(nspeakers)s speakers with the %(category)s speaker category assigned',
                    getattr(team, 'nspeakers_%s' % sc.slug, 0),
                ) % {'nspeakers': getattr(team, 'nspeakers_%s' % sc.slug, 'N/A'), 'category': escape(sc.name)},
            } for team in teams])

        return table

    def get_context_data(self, **kwargs):
        break_categories = self.tournament.breakcategory_set.all()
        json_categories = BreakCategorySerializer(break_categories, many=True).data
        kwargs["break_categories"] = json.dumps(json_categories)
        kwargs["break_categories_length"] = break_categories.count()
        return super().get_context_data(**kwargs)


class UpdateEligibilityEditView(BaseUpdateEligibilityEditView):
    action_log_type = ActionLogEntry.ActionType.BREAK_ELIGIBILITY_EDIT
    participant_model = Team
    participant_tournament_field = 'tournament'
    category_model = BreakCategory
    many_to_many_field = 'break_categories'
    edit_permission = Permission.EDIT_BREAK_ELIGIBILITY


# ==============================================================================
# Elimination Bracket
# ==============================================================================

class PublicEliminationBracketView(PublicTournamentPageMixin, SingleObjectFromTournamentMixin, TemplateView):
    template_name = 'bracket.html'
    model = BreakCategory
    slug_url_kwarg = 'category'
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT

    def is_page_enabled(self, tournament):
        return tournament.pref('public_results') and tournament.pref('public_breaking_teams')

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)

    def get_page_title(self):
        return _("%(category)s Bracket") % {'category': self.object.name}

    def _get_advancing_flags(self, debate, round_obj):
        """Returns a dict of {team_id: bool} for each team in the debate,
        indicating whether they advanced, or None if results aren't available."""
        results_released = self.tournament.pref('all_results_released') or (
            round_obj.completed and not round_obj.silent
        )
        if not (results_released and debate.result_status == Debate.STATUS_CONFIRMED):
            return {}
        scores = TeamScore.objects.filter(
            ballot_submission__confirmed=True,
            debate_team__debate=debate,
        ).select_related('debate_team')
        return {ts.debate_team.team_id: ts.win for ts in scores}

    def get_context_data(self, **kwargs):
        category = self.object
        tournament = self.tournament
        teams_in_debate = tournament.pref('teams_in_debate')

        breaking_teams = category.breakingteam_set.filter(
            break_rank__isnull=False,
        ).order_by('break_rank').select_related('team')

        # Only link through to record pages if the tournament publishes them.
        link_records = tournament.pref('public_record')

        breaking_teams_data = [
            {
                'break_rank': bt.break_rank,
                'team': {
                    'id': bt.team_id,
                    'short_name': bt.team.short_name,
                    'url': reverse_tournament('participants-public-team-record', tournament,
                        kwargs={'pk': bt.team_id}) if link_records else None,
                },
            }
            for bt in breaking_teams
        ]

        rounds_qs = tournament.round_set.filter(
            break_category=category,
            stage=Round.Stage.ELIMINATION,
        ).order_by('seq').prefetch_related(
            'debate_set__debateteam_set__team',
        )

        rounds_data = []
        all_results_released = tournament.pref('all_results_released')
        for round_obj in rounds_qs:
            round_info = {
                'seq': round_obj.seq,
                'name': round_obj.name,
                'drawStatus': round_obj.draw_status,
            }

            if all_results_released or round_obj.draw_status in (Round.Status.RELEASED, Round.Status.TEAMS_RELEASED):
                pairings = []
                for debate in round_obj.debate_set.all():
                    advancing_flags = self._get_advancing_flags(debate, round_obj)
                    teams = []
                    for dt in debate.debateteam_set.all():
                        teams.append({
                            'team_id': dt.team_id,
                            'side': dt.side,
                            'advancing': advancing_flags.get(dt.team_id),
                        })
                    pairings.append({
                        'room_rank': debate.room_rank,
                        'result_status': debate.result_status,
                        'sides_confirmed': debate.sides_confirmed,
                        'teams': sorted(teams, key=lambda t: t['side']),
                    })
                pairings.sort(key=lambda p: p['room_rank'])
                round_info['pairings'] = pairings
            else:
                round_info['pairings'] = None

            rounds_data.append(round_info)

        kwargs['bracket_data'] = json.dumps({
            'breakCategory': {
                'name': category.name,
                'slug': category.slug,
                'breakSize': category.break_size,
            },
            'teamsInDebate': teams_in_debate,
            'breakingTeams': breaking_teams_data,
            'rounds': rounds_data,
            'sideNames': {side: get_side_name(tournament, side, 'abbr') for side in tournament.sides},
        })
        kwargs['category'] = category

        return super().get_context_data(**kwargs)
