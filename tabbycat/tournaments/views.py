import json
import logging
from collections import OrderedDict
from datetime import datetime

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.core.paginator import Paginator
from django.db.models import Count, Prefetch, prefetch_related_objects, Q
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect, resolve_url
from django.utils import formats, timezone
from django.utils.encoding import force_str
from django.utils.html import format_html_join
from django.utils.timezone import get_current_timezone_name
from django.utils.translation import gettext_lazy as _
from django.views.generic import View
from django.views.generic.base import TemplateView
from django.views.generic.edit import FormView, UpdateView
from formtools.wizard.views import SessionWizardView

from actionlog.mixins import LogActionMixin
from actionlog.models import ActionLogEntry
from actionlog.visibility import visible_actions
from adjallocation.models import PreformedPanel
from adjfeedback.models import AdjudicatorBaseScoreHistory, AdjudicatorFeedback
from breakqual.models import BreakCategory
from breakqual.utils import auto_make_break_rounds
from draw.models import Debate, DebateTeam
from notifications.models import BulkNotification
from participants.models import SpeakerCategory, Team, TournamentInstitution
from results.models import BallotSubmission
from results.prefetch import populate_results
from tournaments.models import Round
from users.permissions import has_permission, Permission
from utils.ical import ICalendar
from utils.misc import redirect_round, redirect_tournament, reverse_round, reverse_tournament
from utils.mixins import (AdministratorMixin, AssistantMixin, CacheMixin, TabbycatPageTitlesMixin,
                          WarnAboutDatabaseUseMixin, WarnAboutLegacySendgridConfigVarsMixin)
from utils.tables import TabbycatTableBuilder
from utils.views import FormSetMixin, ModelFormSetView, PostOnlyRedirectView, VueTableTemplateView
from venues.models import Venue

from .forms import (clear_all_round_caches, RoundRobinPrelimSetupForm, RoundWeightForm, ScheduleEventForm,
                    SetCurrentRoundMultipleBreakCategoriesForm, SetCurrentRoundSingleBreakCategoryForm,
                    TournamentConfigureForm, TournamentStartForm)
from .mixins import PublicTournamentPageMixin, RoundMixin, TournamentMixin
from .models import ScheduleEvent, Tournament
from .utils import auto_make_rounds_rr, DRAW_FORMAT_ROUND_ROBIN, get_side_name

User = get_user_model()
logger = logging.getLogger(__name__)


def _create_tournament_wizard_show_rr_setup(wizard):
    cfg = wizard.get_cleaned_data_for_step('configure')
    return bool(cfg and cfg.get('draw_format') == DRAW_FORMAT_ROUND_ROBIN)


class PublicSiteIndexView(WarnAboutDatabaseUseMixin, WarnAboutLegacySendgridConfigVarsMixin, TemplateView):
    template_name = 'site_index.html'

    def get(self, request, *args, **kwargs):
        tournaments = Tournament.objects.all()
        if request.GET.get('redirect', '') == 'false':
            return super().get(request, *args, **kwargs)
        if tournaments.count() == 1 and not request.user.is_authenticated:
            logger.debug('One tournament only, user is: %s, redirecting to tournament-public-index', request.user)
            return redirect_tournament('tournament-public-index', tournaments.first())
        elif not tournaments.exists() and not User.objects.exists():
            logger.debug('No users and no tournaments, redirecting to blank-site-start')
            return redirect('blank-site-start')
        else:
            return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        kwargs['tournaments'] = Tournament.objects.filter(active=True)
        kwargs['inactive'] = Tournament.objects.filter(active=False)
        return super().get_context_data(**kwargs)


class TournamentPublicHomeView(CacheMixin, TournamentMixin, TemplateView):
    template_name = 'public_tournament_index.html'

    def get_context_data(self, **kwargs):
        kwargs['public_index'] = True
        return super().get_context_data(**kwargs)


def overview_actions(user, tournament):
    return visible_actions(user, tournament).select_related(
        'content_type', 'tournament', 'user',
    ).order_by('-timestamp', '-pk')


def prefetch_action_objects(actions):
    logged_ballots = BallotSubmission.objects.select_related('debate__round__tournament').prefetch_related(
        Prefetch('debate__debateteam_set', queryset=DebateTeam.objects.select_related('team')),
    )
    # GenericPrefetch resolves the content type of every supplied queryset.
    logged_models = {action.content_type.model_class() for action in actions if action.content_type_id}
    content_querysets = [
        logged_ballots,
        AdjudicatorBaseScoreHistory.objects.select_related('adjudicator'),
        AdjudicatorFeedback.objects.select_related('adjudicator'),
        PreformedPanel.objects.select_related('round'),
        ScheduleEvent.objects.select_related('tournament', 'round'),
        SpeakerCategory.objects.select_related('tournament'),
        Team.objects.select_related('tournament'),
        TournamentInstitution.objects.select_related('tournament', 'institution'),
        Venue.objects.prefetch_related('venuecategory_set'),
    ]
    prefetch_related_objects(actions, GenericPrefetch(
        'content_object', [queryset for queryset in content_querysets if queryset.model in logged_models],
    ))


class ActionHistoryView(AdministratorMixin, TournamentMixin, TemplateView):
    template_name = 'action_history.html'
    view_permission = Permission.VIEW_ACTIONLOGENTRIES

    def get_context_data(self, **kwargs):
        actions = overview_actions(self.request.user, self.tournament)
        params = self.request.GET
        for key in ('type', 'agent'):
            if params.get(key):
                actions = actions.filter(**{key: params[key]})
        if params.get('user'):
            actions = actions.filter(user__username__icontains=params['user'])
        page = Paginator(actions, 50).get_page(params.get('page'))
        prefetch_action_objects(page.object_list)
        return super().get_context_data(
            page=page, types=ActionLogEntry.ActionType.choices, agents=ActionLogEntry.Agent.choices,
            actions=[{**a.serialize, 'timestamp': timezone.localtime(a.timestamp).strftime('%Y-%m-%d %H:%M:%S %Z')}
                     for a in page], **kwargs,
        )


class BaseTournamentDashboardHomeView(TournamentMixin, WarnAboutDatabaseUseMixin, WarnAboutLegacySendgridConfigVarsMixin, TemplateView):

    def get_context_data(self, **kwargs):
        t = self.tournament
        updates = 10 # Number of items to fetch

        kwargs["round"] = t.current_round
        kwargs["tournament_slug"] = t.slug
        kwargs["readthedocs_version"] = settings.READTHEDOCS_VERSION
        kwargs["blank"] = not (t.team_set.exists() or t.adjudicator_set.exists() or t.venue_set.exists())

        action_perm = has_permission(self.request.user, 'view.actionlogentry', self.tournament)
        if action_perm:
            kwargs['show_action_history'] = True
            actions = list(overview_actions(self.request.user, t)[:updates])
            prefetch_action_objects(actions)
            kwargs["initialActions"] = json.dumps([a.serialize for a in actions])
        else:
            kwargs["initialActions"] = json.dumps([])

        results_perm = has_permission(self.request.user, 'view.ballotsubmission', self.tournament)
        if results_perm:
            ballots = list(BallotSubmission.objects.filter(
                debate__round=t.current_round, confirmed=True,
            ).select_related('debate__round__tournament').prefetch_related(
                'debate__debateadjudicator_set__adjudicator__institution',
            ).order_by('-timestamp', '-pk')[:updates])
            populate_results(ballots, tournament=t)
            subs = [ballot.serialize_like_actionlog for ballot in ballots]
            kwargs["initialBallots"] = json.dumps(subs)
        else:
            kwargs["initialBallots"] = json.dumps([])

        status = t.current_round.draw_status
        kwargs["total_debates"] = t.current_round.debate_set.count()
        graph_perm = has_permission(self.request.user, 'view.ballotsubmission.graph', self.tournament)
        if (status == Round.Status.CONFIRMED or status == Round.Status.RELEASED) and graph_perm:
            ballots = BallotSubmission.objects.filter(
                debate__round=t.current_round, discarded=False).select_related(
                'submitter', 'participant_submitter', 'debate')
            stats = [{'ballot': bs.serialize(t)} for bs in ballots]
            kwargs["initial_graph_data"] = json.dumps(stats)
        else:
            kwargs["initial_graph_data"] = json.dumps([])

        kwargs["overview_permissions"] = json.dumps({
            "graph": graph_perm,
            "actionlog": action_perm,
            "results": results_perm,
        })

        return super().get_context_data(**kwargs)


class TournamentAssistantHomeView(AssistantMixin, BaseTournamentDashboardHomeView):
    template_name = 'assistant_tournament_index.html'


class TournamentAdminHomeView(AdministratorMixin, BaseTournamentDashboardHomeView):
    template_name = 'tournament_index.html'
    view_permission = True


class CompleteRoundCheckView(AdministratorMixin, RoundMixin, TemplateView):
    template_name = 'round_complete_check.html'
    view_permission = True

    def get_context_data(self, **kwargs):
        prior_rounds_not_completed = self.tournament.round_set.filter(
            Q(break_category=self.round.break_category) | Q(break_category__isnull=True),
            completed=False, seq__lt=self.round.seq,
        )
        kwargs['number_of_prior_rounds_not_completed'] = prior_rounds_not_completed.count()
        kwargs['prior_rounds_not_completed'] = format_html_join(
            ", ",
            "<a href=\"{}\" class=\"alert-link\">{}</a>",
            ((reverse_round('tournament-complete-round-check', r), r.name)
                for r in prior_rounds_not_completed),
        )

        kwargs['num_unconfirmed'] = self.round.debate_set.filter(
            result_status__in=[Debate.STATUS_NONE, Debate.STATUS_DRAFT]).count()
        kwargs['increment_ok'] = kwargs['num_unconfirmed'] == 0
        kwargs['emails_sent'] = BulkNotification.objects.filter(
            tournament=self.tournament, round=self.round, event=BulkNotification.EventType.POINTS).exists()
        return super().get_context_data(**kwargs)


class CompleteRoundToggleSilentView(AdministratorMixin, RoundMixin, PostOnlyRedirectView):
    round_redirect_pattern_name = 'tournament-complete-round-check'
    edit_permission = Permission.SILENCE_ROUND

    def post(self, request, *args, **kwargs):
        self.round.silent = request.POST["state"] != "True"
        self.round.save()

        if self.round.silent:
            messages.success(request, _("%(round)s has been marked as silent.") % {'round': self.round.name})
        else:
            messages.success(request, _("%(round)s has been unmarked as silent.") % {'round': self.round.name})

        return super().post(request, *args, **kwargs)


class CompleteRoundView(RoundMixin, AdministratorMixin, LogActionMixin, PostOnlyRedirectView):

    action_log_type = ActionLogEntry.ActionType.ROUND_COMPLETE
    edit_permission = Permission.CONFIRM_ROUND

    def post(self, request, *args, **kwargs):
        self.round.completed = True
        self.round.save()
        self.log_action(round=self.round, content_object=self.round)

        incomplete_rounds = self.tournament.round_set.filter(completed=False)

        if not incomplete_rounds.exists():
            messages.success(request, _("%(round)s has been marked as completed. "
                "All rounds are now completed, so you're done with the tournament! "
                "Congratulations!") % {'round': self.round.name})
            return redirect_tournament('tournament-admin-home', self.tournament)

        elif not self.round.next:
            messages.success(request, _("%(round)s has been marked as completed. "
                "That's the last round in that sequence! Going back to the first "
                "round that hasn't been marked as completed.") % {'round': self.round.name})
            # guaranteed to exist, otherwise the first 'if' statement would have been false
            round_for_redirect = incomplete_rounds.order_by('seq').first()
            return redirect_round('availability-index', round_for_redirect)

        if (self.round.stage == Round.Stage.PRELIMINARY and
                self.round.next.stage == Round.Stage.ELIMINATION):

            incomplete_prelim_rounds = incomplete_rounds.filter(stage=Round.Stage.PRELIMINARY)

            if not incomplete_prelim_rounds.exists():
                messages.success(request, _("%(round)s has been marked as completed. "
                    "You've made it to the end of the preliminary rounds! Congratulations! "
                    "The next step is to generate the break.") % {'round': self.round.name})
                return redirect_tournament('breakqual-index', self.tournament)

            else:
                messages.success(request, _("%(round)s has been marked as completed. "
                    "That was the last preliminary round, but one or more preliminary "
                    "rounds are still not completed. Going back to the first incomplete "
                    "preliminary round.") % {'round': self.round.name})
                round_for_redirect = incomplete_prelim_rounds.order_by('seq').first()
                return redirect_round('availability-index', round_for_redirect)

        else:
            messages.success(request, _("%(this_round)s has been marked as completed. "
                "Moving on to %(next_round)s! Woohoo! Keep it up!") % {
                'this_round': self.round.name, 'next_round': self.round.next.name,
            })
            return redirect_round('availability-index', self.round.next)


class CreateTournamentWizardView(AdministratorMixin, WarnAboutDatabaseUseMixin, SessionWizardView):
    """Create a tournament and apply initial configuration in one wizard (session-backed)."""

    form_list = [
        ('basics', TournamentStartForm),
        ('configure', TournamentConfigureForm),
        ('rr_setup', RoundRobinPrelimSetupForm),
    ]
    condition_dict = {
        'rr_setup': _create_tournament_wizard_show_rr_setup,
    }
    template_name = "create_tournament.html"
    db_warning_severity = messages.ERROR

    def get_context_data(self, form, **kwargs):
        context = super().get_context_data(form=form, **kwargs)
        demo_datasets = [
            ('minimal8team', _("8-team generic dataset")),
            ('australs24team', _("24-team Australs dataset")),
            ('bp88team', _("88-team BP dataset")),
        ]
        context['demo_datasets'] = demo_datasets
        demo_slugs = [slug for slug, _ in demo_datasets]
        context['preexisting'] = Tournament.objects.filter(slug__in=demo_slugs).values_list('slug', flat=True)
        return context

    def get_form_kwargs(self, step=None, **kwargs):
        kwargs = super().get_form_kwargs(step=step, **kwargs)
        if step == 'configure':
            kwargs.setdefault('instance', Tournament())
        return kwargs

    def done(self, form_list, form_dict, **kwargs):
        configure = form_dict['configure']
        draw_rr = configure.cleaned_data.get('draw_format') == DRAW_FORMAT_ROUND_ROBIN
        rr_form = form_dict.get('rr_setup') if draw_rr else None
        panels = max(1, int(rr_form.cleaned_data['prelim_panels'])) if rr_form else 1
        skip_rounds = draw_rr and panels > 1

        t = form_dict['basics'].save(skip_rounds=skip_rounds)
        configure.instance = t
        configure.save(skip_rounds=skip_rounds)

        if draw_rr and rr_form:
            num_rr = form_dict['basics'].cleaned_data['num_prelim_rounds']
            t.preferences['draw_rules__prelim_panels'] = panels
            if skip_rounds:
                auto_make_rounds_rr(t, num_rr, panels=panels)
                open_break = BreakCategory.objects.filter(tournament=t, is_general=True).first()
                if open_break:
                    auto_make_break_rounds(open_break, t, False)
            else:
                t.round_set.filter(stage=Round.Stage.PRELIMINARY).update(draw_type=Round.DrawType.ROUNDROBIN)
            clear_all_round_caches(t)

        messages.success(self.request, _("Tournament %(name)s is ready.") % {'name': t.short_name or t.name})
        return HttpResponseRedirect(reverse_tournament('tournament-admin-home', tournament=t))


class ConfigureTournamentView(AdministratorMixin, TournamentMixin, UpdateView):
    model = Tournament
    form_class = TournamentConfigureForm
    template_name = "configure_tournament.html"
    slug_url_kwarg = 'tournament_slug'

    def get_success_url(self):
        t = self.tournament
        return reverse_tournament('tournament-admin-home', tournament=t)


class SetCurrentRoundView(AdministratorMixin, TournamentMixin, FormView):
    template_name = 'set_current_round.html'
    slug_url_kwarg = 'tournament_slug'
    redirect_field_name = 'next'
    page_title = _('Set Current Round')
    page_emoji = '🙏'

    view_permission = True
    edit_permission = Permission.CONFIRM_ROUND

    def get_form_class(self):
        if self.tournament.breakcategory_set.count() <= 1:
            return SetCurrentRoundSingleBreakCategoryForm
        else:
            return SetCurrentRoundMultipleBreakCategoriesForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['tournament'] = self.tournament
        return kwargs

    def get_redirect_to(self, use_default=True):
        redirect_to = self.request.POST.get(
            self.redirect_field_name,
            self.request.GET.get(self.redirect_field_name, ''),
        )
        if not redirect_to and use_default:
            return reverse_tournament('tournament-admin-home', tournament=self.tournament)
        else:
            return redirect_to

    def form_valid(self, form):
        form.save()
        return super().form_valid(form)

    def get_success_url(self):
        from django.utils.http import url_has_allowed_host_and_scheme
        # Copied from django.contrib.auth.views.LoginView.get_success_url
        redirect_to = self.get_redirect_to(use_default=True)
        url_is_safe = url_has_allowed_host_and_scheme(
            url=redirect_to,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        )
        if not url_is_safe:
            return resolve_url(settings.LOGIN_REDIRECT_URL)
        return redirect_to

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({
            self.redirect_field_name: self.get_redirect_to(use_default=False),
        })
        return context


class SetRoundWeightingsView(AdministratorMixin, TournamentMixin, FormView):
    template_name = 'set_round_weights.html'
    form_class = RoundWeightForm
    view_permission = True
    edit_permission = Permission.EDIT_ROUND

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['tournament'] = self.tournament
        return kwargs

    def form_valid(self, form):
        form.save()
        messages.success(self.request, _("Successfully set round weights for tapered scoring."))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse_tournament('options-tournament-index', self.tournament)


class FixDebateTeamsView(AdministratorMixin, TournamentMixin, TemplateView):
    template_name = "fix_debate_teams.html"

    def get_incomplete_debates(self):
        annotations = {  # annotates with the number of DebateTeams on each side in the debate
            side: Count('debateteam', filter=Q(debateteam__side=side), distinct=True)
            for side in self.tournament.sides
        }
        debates = Debate.objects.filter(round__tournament=self.tournament)
        debates = debates.prefetch_related('debateteam_set__team').annotate(**annotations)

        # A debate is incomplete if there isn't exactly one team on each side
        incomplete_debates = debates.filter(~Q(**{side: 1 for side in self.tournament.sides}))

        # Finally, go through and populate lists of teams on each side
        for debate in incomplete_debates:
            debate.teams_on_each_side = OrderedDict((side, []) for side in self.tournament.sides)
            for dt in debate.debateteam_set.all():
                try:
                    debate.teams_on_each_side[dt.side].append(dt.team)
                except KeyError:
                    pass

        return incomplete_debates

    def get_context_data(self, **kwargs):
        kwargs['side_names'] = [get_side_name(self.tournament, side, 'full') for side in self.tournament.sides]
        kwargs['incomplete_debates'] = self.get_incomplete_debates()
        return super().get_context_data(**kwargs)

    def dispatch(self, request, *args, **kwargs):
        # bypass the TournamentMixin checks, to avoid potential redirect loops
        return TemplateView.dispatch(self, request, *args, **kwargs)


class StyleGuideView(TemplateView, TabbycatPageTitlesMixin):
    template_name = 'admin/style_guide.html'
    page_subtitle = 'Contextual sub title'


class SetTournamentScheduleView(AdministratorMixin, LogActionMixin, TournamentMixin, ModelFormSetView):
    template_name = 'tournament_schedule_edit.html'
    formset_model = ScheduleEvent
    form_class = ScheduleEventForm

    edit_permission = Permission.EDIT_EVENTS
    view_permission = Permission.VIEW_EVENTS

    def get_formset_factory_kwargs(self):
        can_edit = has_permission(self.request.user, self.get_edit_permission(), self.tournament)
        kwargs = super().get_formset_factory_kwargs()
        kwargs.update({
            'form': self.form_class,
            'extra': 0,
            'can_delete': can_edit,
        })
        return kwargs

    def get_formset_kwargs(self):
        kwargs = super().get_formset_kwargs()
        kwargs.update({
            'form_kwargs': {'tournament': self.tournament},
        })
        return kwargs

    def get_formset(self):
        formset = super().get_formset()
        if not has_permission(self.request.user, self.get_edit_permission(), self.tournament):
            for form in formset:
                for field in form.fields.values():
                    field.disabled = True
        return formset

    def get_formset_queryset(self):
        return self.tournament.scheduleevent_set.select_related('round')

    @staticmethod
    def _serialize_datetime(value):
        if not value:
            return {'date': '', 'time': '', 'raw': None}

        if isinstance(value, datetime):
            if timezone.is_aware(value):
                value = timezone.localtime(value)
            return {
                'date': value.date().isoformat(),
                'time': value.strftime('%H:%M'),
                'raw': None,
            }
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return {'date': '', 'time': '', 'raw': value}
            if timezone.is_aware(parsed):
                parsed = timezone.localtime(parsed)
            return {
                'date': parsed.date().isoformat(),
                'time': parsed.strftime('%H:%M'),
                'raw': None,
            }
        return {'date': '', 'time': '', 'raw': force_str(value)}

    def _serialize_schedule_form(self, form, index):
        start = self._serialize_datetime(form['start_time'].value())
        end = self._serialize_datetime(form['end_time'].value())
        errors = {
            field: [force_str(error) for error in field_errors]
            for field, field_errors in form.errors.items()
            if field != '__all__'
        }
        can_delete = 'DELETE' in form.fields

        return {
            'formIndex': index,
            'id': force_str(form['id'].value() or ''),
            'type': force_str(form['type'].value() or ScheduleEvent.Types.OTHER),
            'title': force_str(form['title'].value() or ''),
            'startDate': start['date'],
            'startTime': start['time'],
            'startRaw': start['raw'],
            'endDate': end['date'],
            'endTime': end['time'],
            'endRaw': end['raw'],
            'round': force_str(form['round'].value() or ''),
            'deleted': bool(form['DELETE'].value()) if can_delete else False,
            'errors': errors,
            'nonFieldErrors': [force_str(error) for error in form.non_field_errors()],
        }

    def _serialize_schedule_editor(self, formset, can_edit):
        empty_form = formset.empty_form
        return {
            'events': [
                self._serialize_schedule_form(form, index)
                for index, form in enumerate(formset.forms)
            ],
            'management': {
                'prefix': formset.prefix,
                'totalForms': formset.total_form_count(),
                'initialForms': formset.initial_form_count(),
                'minNumForms': force_str(formset.management_form['MIN_NUM_FORMS'].value() or 0),
                'maxNumForms': force_str(formset.management_form['MAX_NUM_FORMS'].value() or 1000),
            },
            'typeChoices': [
                [force_str(value), force_str(label)]
                for value, label in empty_form.fields['type'].choices
            ],
            'roundChoices': [
                [force_str(value), force_str(label)]
                for value, label in empty_form.fields['round'].choices
            ],
            'defaultEventType': ScheduleEvent.Types.OTHER,
            'canEdit': can_edit,
            'timezoneLabel': get_current_timezone_name(),
            'nonFormErrors': [force_str(error) for error in formset.non_form_errors()],
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        can_edit = has_permission(self.request.user, self.get_edit_permission(), self.tournament)
        context['schedule_editor_data'] = self._serialize_schedule_editor(context['formset'], can_edit)
        return context

    def log_formset_changes(self, changes):
        actions = {
            'created': ActionLogEntry.ActionType.SCHEDULE_EVENT_CREATE,
            'updated': ActionLogEntry.ActionType.SCHEDULE_EVENT_EDIT,
            'deleted': ActionLogEntry.ActionType.SCHEDULE_EVENT_DELETE,
        }
        for event, item in changes:
            self.log_action(type=actions[item['operation']], content_object=event,
                            change_data={'items': [item]})

    def save_formset(self, formset):
        instances = formset.save(commit=False)
        for ev in instances:
            ev.tournament = self.tournament
            ev.save()

        deleted = formset.deleted_objects
        for ev in deleted:
            ev.delete()

        nsaved = len(instances)
        ndeleted = len(deleted)
        messages.success(
            self.request,
            f"Saved {nsaved} event(s), deleted {ndeleted}.",
        )

        return FormSetMixin.formset_valid(self, formset)

    def get_success_url(self):
        return reverse_tournament('tournament-set-schedule', self.tournament)


class PublicScheduleView(PublicTournamentPageMixin, VueTableTemplateView):
    template_name = 'public_tournament_schedule.html'
    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT
    public_page_preference = 'public_schedule'
    page_title = _("Tournament Schedule")
    page_emoji = '⏳'
    tables_orientation = 'rows'

    def get_tables(self):
        events = self.tournament.scheduleevent_set.select_related('round')
        events_by_day = OrderedDict()
        for event in events:
            day = timezone.localtime(event.start_time).date()
            events_by_day.setdefault(day, []).append(event)

        if not events_by_day:
            table = TabbycatTableBuilder(view=self, sort_key='start_time')
            table.add_schedule_event_columns([], include_date=False)
            return [table]

        tables = []
        for day, day_events in events_by_day.items():
            table = TabbycatTableBuilder(
                view=self,
                title=formats.date_format(day, format='DATE_FORMAT', use_l10n=True),
                sort_key='start_time',
            )
            table.add_schedule_event_columns(day_events, include_date=False)
            tables.append(table)
        return tables

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['schedule_timezone_label'] = get_current_timezone_name()
        return context


class PublicScheduleICalendarView(PublicTournamentPageMixin, View):
    """Expose the public tournament schedule as an iCalendar feed."""

    cache_timeout = settings.PUBLIC_SLOW_CACHE_TIMEOUT
    public_page_preference = 'public_schedule'

    def get(self, request, *args, **kwargs):
        schedule_url = request.build_absolute_uri(
            reverse_tournament('tournament-public-schedule', self.tournament),
        )
        calendar = ICalendar(
            name=_("%(tournament)s Schedule") % {'tournament': self.tournament.name},
            timezone_name=settings.TIME_ZONE,
            prodid='-//Tabbycat//Tournament Schedule//EN',
        )
        for event in self.tournament.scheduleevent_set.select_related('round'):
            calendar.add_event(
                uid=f'schedule-event-{event.pk}-{self.tournament.slug}@{request.get_host()}',
                start=event.start_time,
                end=event.end_time,
                summary=event.display_title,
                url=schedule_url,
            )

        response = HttpResponse(calendar.to_ical(), content_type='text/calendar; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{self.tournament.slug}-schedule.ics"'
        return response
