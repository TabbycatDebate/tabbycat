import logging
from typing import Any, Dict, List, TYPE_CHECKING

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.utils.html import escape
from django.utils.text import format_lazy
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from checkins.models import PersonIdentifier
from checkins.utils import get_unexpired_checkins
from notifications.models import BulkNotification, SentMessage
from notifications.views import RoleColumnMixin, TournamentTemplateEmailCreateView
from participants.models import Adjudicator, Person, Speaker, SpeakerCategory
from participants.tables import AdjudicatorDebateTable, TeamDebateTable
from participants.views import BaseRecordView
from tournaments.mixins import PersonalizablePublicTournamentPageMixin, SingleObjectByRandomisedUrlMixin, TournamentMixin
from tournaments.models import Round
from users.permissions import Permission
from utils.misc import reverse_tournament
from utils.mixins import AdministratorMixin
from utils.tables import TabbycatTableBuilder
from utils.views import PostOnlyRedirectView, VueTableTemplateView

from .utils import populate_url_keys

if TYPE_CHECKING:
    from django.db.models import QuerySet
    from django.http.request import HttpRequest
    from django.http.response import HttpResponseRedirect

    from tournaments.models import Tournament

logger = logging.getLogger(__name__)


class RandomisedUrlsMixin(AdministratorMixin, TournamentMixin):

    def get_context_data(self, **kwargs) -> Dict[str, Any]:
        # These are used to choose the nav display
        tournament = self.tournament
        kwargs['exists'] = tournament.participants.exclude(Q(url_key__isnull=True) | Q(url_key='')).exists()
        kwargs['blank_exists'] = tournament.participants.filter(Q(url_key__isnull=True) | Q(url_key='')).exists()
        kwargs['to_email_exists'] = self.get_participants_to_email().exists()
        return super().get_context_data(**kwargs)

    def get_participants_to_email(self, already_sent: bool = False) -> 'QuerySet[Person]':
        subquery = SentMessage.objects.filter(
            notification__event=BulkNotification.EventType.URL,
            notification__tournament=self.tournament, email=OuterRef('email'),
        )
        people = self.tournament.participants.filter(
            email__isnull=False,
        ).exclude(
            Q(url_key__isnull=True) | Q(url_key='') | Q(email=""),
        ).annotate(
            already_sent=Exists(subquery),
        ).filter(already_sent=already_sent)
        return people


class RandomisedUrlsView(RandomisedUrlsMixin, VueTableTemplateView):

    view_permission = Permission.VIEW_PRIVATE_URLS
    template_name = 'private_urls.html'
    tables_orientation = 'columns'

    def add_url_columns(self, table: TabbycatTableBuilder, people: 'QuerySet[Person]', request: 'HttpRequest') -> TabbycatTableBuilder:
        def build_url(person):
            if not person.url_key:
                return {'text': _("no URL"), 'class': 'text-warning'}
            path = reverse_tournament('privateurls-person-index', self.tournament,
                kwargs={'url_key': person.url_key})
            return {'text': escape(request.build_absolute_uri(path)), 'class': 'small mixed-text'}

        def build_link(person):
            if not person.url_key:
                return ''
            path = reverse_tournament('privateurls-person-index', self.tournament,
                kwargs={'url_key': person.url_key})
            return {'text': "🔗", 'link': path}

        table.add_column(
            {'title': _("URL"), 'key': "url"},
            [build_url(person) for person in people],
        )
        table.add_column(
            {'title': "", 'key': "key"},
            [build_link(person) for person in people],
        )
        return table

    def get_speakers_table(self) -> TabbycatTableBuilder:
        speakers = Speaker.objects.select_related('team').prefetch_related('team__speaker_set').filter(team__tournament=self.tournament)
        table = TabbycatTableBuilder(view=self, title=_("Speakers"), sort_key="name")
        table.add_speaker_columns(speakers, categories=False)
        table.add_column(
            {'key': 'team', 'tooltip': _("Team"), 'icon': 'users'},
            [table._team_cell(speaker.team, show_emoji=True) for speaker in speakers],
        )
        self.add_url_columns(table, speakers, self.request)

        return table

    def get_adjudicators_table(self) -> TabbycatTableBuilder:
        tournament = self.tournament

        adjudicators = Adjudicator.objects.filter(tournament=tournament)
        table = TabbycatTableBuilder(view=self, title=_("Adjudicators"), sort_key="name")
        table.add_adjudicator_columns(adjudicators, show_institutions=False, show_metadata=False)
        self.add_url_columns(table, adjudicators, self.request)

        return table

    def get_tables(self) -> List[TabbycatTableBuilder]:
        return [self.get_adjudicators_table(), self.get_speakers_table()]


class GenerateRandomisedUrlsView(AdministratorMixin, TournamentMixin, PostOnlyRedirectView):

    tournament_redirect_pattern_name = 'privateurls-list'
    edit_permission = Permission.GENERATE_PRIVATE_URLS

    def post(self, request: 'HttpRequest', *args, **kwargs) -> 'HttpResponseRedirect':
        tournament = self.tournament

        nexisting_people = tournament.participants.exclude(Q(url_key__isnull=True) | Q(url_key='')).count()
        blank_people = tournament.participants.filter(Q(url_key__isnull=True) | Q(url_key=''))
        nblank_people = blank_people.count()

        if nblank_people == 0:
            messages.error(self.request, _("All participants already have private URLs. "
                "If you want to delete them, use the Edit Database area."))

        else:
            populate_url_keys(blank_people)

            generated_urls_message = ngettext(
                "A private URL was generated for %(nblank_people)d person.",
                "Private URLs were generated for all %(nblank_people)d people.",
                nblank_people,
            ) % {'nblank_people': nblank_people}
            non_generated_urls_message = ngettext(
                "The already-existing private URL for %(nexisting_people)d person was left intact.",
                "The already-existing private URLs for %(nexisting_people)d people were left intact.",
                nexisting_people,
            ) % {'nexisting_people': nexisting_people}

            if nexisting_people == 0:
                messages.success(self.request, generated_urls_message)
            else:
                messages.success(self.request, format_lazy(generated_urls_message, " ", non_generated_urls_message))

        return super().post(request, *args, **kwargs)


class EmailRandomisedUrlsView(RoleColumnMixin, TournamentTemplateEmailCreateView):
    page_subtitle = _("Private URLs")
    event = BulkNotification.EventType.URL
    subject_template = 'url_email_subject'
    message_template = 'url_email_message'

    tournament_redirect_pattern_name = 'privateurls-list'
    template_variables = TournamentTemplateEmailCreateView.template_variables + [
        ("URL", _("recipient private URL")),
        ("KEY", _("recipient private URL key")),
    ]

    def get_default_send_queryset(self) -> 'QuerySet[Person]':
        return super().get_default_send_queryset().exclude(url_key__isnull=True).exclude(url_key='')

    def get_valid_email_recipient_ids(self, selected_ids: List[int]) -> List[int]:
        valid_ids = super().get_valid_email_recipient_ids(selected_ids)
        recipients = self.get_queryset().in_bulk(valid_ids)
        recipients_without_url = [recipients[pk] for pk in valid_ids if not recipients[pk].url_key]

        if recipients_without_url:
            recipient_names = ", ".join(recipient.name for recipient in recipients_without_url)
            messages.warning(self.request, ngettext(
                "The email to %(recipients)s was not queued because they don't have a private URL. "
                "Generate private URLs for them first.",
                "Emails to %(recipients)s were not queued because they don't have private URLs. "
                "Generate private URLs for them first.",
                len(recipients_without_url),
            ) % {'recipients': recipient_names})

        return [pk for pk in valid_ids if recipients[pk].url_key]

    def get_extra(self) -> Dict[str, Any]:
        extra = super().get_extra()
        extra['url'] = self.request.build_absolute_uri(reverse_tournament('privateurls-person-index', self.tournament, kwargs={'url_key': '0'}))[:-2]
        return extra

    def get_table(self) -> TabbycatTableBuilder:
        table = super().get_table()

        data = []
        for p in self.get_queryset():
            cell = {
                'text': escape(p.url_key) or _("no URL"),
                'class': 'small' if p.url_key else 'small text-warning',
            }
            if p.url_key:
                cell['link'] = self.request.build_absolute_uri(
                    reverse_tournament('privateurls-person-index', self.tournament, kwargs={'url_key': p.url_key}))
            data.append(cell)

        table.add_column({'key': 'url', 'tooltip': _("URL Key"), 'icon': 'terminal'}, data)

        return table


class PersonIndexView(SingleObjectByRandomisedUrlMixin, PersonalizablePublicTournamentPageMixin, VueTableTemplateView):
    template_name = 'private_url_landing.html'
    model = Person

    slug_field = 'url_key'
    slug_url_kwarg = 'url_key'

    table_title = _("Debates")

    def is_page_enabled(self, tournament: 'Tournament') -> bool:
        return True

    def get_queryset(self) -> 'QuerySet[Person]':
        return self.model.objects.filter(
            Q(adjudicator__tournament=self.tournament) | Q(speaker__team__tournament=self.tournament)).prefetch_related(
            Prefetch('speaker__categories', queryset=SpeakerCategory.objects.filter(public=True)))

    def get_table(self) -> TabbycatTableBuilder:
        if hasattr(self.object, 'adjudicator'):
            return AdjudicatorDebateTable.get_table(self, self.object.adjudicator)
        else:
            return TeamDebateTable.get_table(self, self.object.speaker.team)

    def get_context_data(self, **kwargs) -> Dict[str, Any]:
        self.object = self.get_object()
        t = self.tournament

        draw_released = False
        try:
            checkin_id = PersonIdentifier.objects.get(person=self.object)
            kwargs['checkins_used'] = True
            kwargs['identifier'] = checkin_id

            checkins = get_unexpired_checkins(t, 'checkin_window_people')

            try:
                kwargs['event'] = checkins.filter(identifier=checkin_id).first()
            except ObjectDoesNotExist:
                kwargs['event'] = False
        except ObjectDoesNotExist:
            kwargs['checkins_used'] = False

        if hasattr(self.object, 'adjudicator'):
            kwargs['debateadjudications'] = BaseRecordView.allocations_set(self.object.adjudicator, False, self.tournament)
            draw_released = t.current_round.draw_status == Round.Status.RELEASED
        else:
            team = self.object.speaker.team
            kwargs['debateteams'] = BaseRecordView.allocations_set(team, False, self.tournament)
            draw_released = t.current_round.draw_status in [
                Round.Status.TEAMS_RELEASED,
                Round.Status.RELEASED,
            ]

            if invitation := team.invitation_set.first():
                kwargs['speaker_invite_link'] = self.request.build_absolute_uri(
                    reverse_tournament('reg-create-speaker', self.tournament, kwargs={'pk': team.pk}) + '?key=' + invitation.url_key,
                )

        kwargs['draw_released'] = draw_released
        kwargs['feedback_pref'] = t.pref('participant_feedback') == 'private-urls'
        kwargs['ballots_pref'] = t.pref('participant_ballots') == 'private-urls'
        kwargs['vapid_application_server_key'] = settings.PUSH_NOTIFICATIONS_SETTINGS['application_server_key']

        return super().get_context_data(**kwargs)
