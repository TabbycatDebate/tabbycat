import json
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import formats, timezone

from actionlog.models import ActionLogEntry
from adjfeedback.models import AdjudicatorBaseScoreHistory
from draw.models import Debate
from participants.models import Adjudicator
from results.models import BallotSubmission
from tournaments.models import Round, ScheduleEvent, Tournament
from users.models import UserPermission
from users.permissions import Permission
from utils.misc import reverse_tournament


class DashboardQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser('dashboard-admin')
        cls.tournament = Tournament.objects.create(slug='dashboard')
        cls.round = Round.objects.create(tournament=cls.tournament, seq=1, draw_status=Round.Status.CONFIRMED)

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse_tournament('tournament-admin-home', self.tournament)

    def test_feedback_score_log_queries_stay_flat(self):
        def add_score(index):
            adjudicator = Adjudicator.objects.create(tournament=self.tournament, name=f'Judge {index}')
            score = AdjudicatorBaseScoreHistory.objects.create(adjudicator=adjudicator, round=self.round, score=3)
            ActionLogEntry.objects.create(
                tournament=self.tournament, user=self.user, content_object=score,
                type=ActionLogEntry.ActionType.TEST_SCORE_EDIT,
            )

        add_score(0)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        with CaptureQueriesContext(connection) as small:
            response = self.client.get(self.url)
        self.assertEqual([action['param'] for action in json.loads(response.context['initialActions'])], ['Judge 0 (3.0)'])

        for index in range(1, 8):
            add_score(index)
        with self.assertNumQueries(len(small)):
            response = self.client.get(self.url)
        self.assertCountEqual(
            [action['param'] for action in json.loads(response.context['initialActions'])],
            [f'Judge {index} (3.0)' for index in range(8)],
        )

    def test_results_graph_queries_stay_flat_for_participant_submissions(self):
        def add_ballot(index):
            submitter = Adjudicator.objects.create(tournament=self.tournament, name=f'Submitter {index}')
            BallotSubmission.objects.create(
                debate=Debate.objects.create(round=self.round), participant_submitter=submitter,
                submitter_type=BallotSubmission.Submitter.PUBLIC,
            )

        add_ballot(0)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        with CaptureQueriesContext(connection) as small:
            response = self.client.get(self.url)
        self.assertEqual(len(json.loads(response.context['initial_graph_data'])), 1)

        for index in range(1, 8):
            add_ballot(index)
        with self.assertNumQueries(len(small)):
            response = self.client.get(self.url)
        ballots = [row['ballot'] for row in json.loads(response.context['initial_graph_data'])]
        self.assertCountEqual([ballot['submitter'] for ballot in ballots], [f'Submitter {index}' for index in range(8)])
        self.assertTrue(all(ballot['private_url'] for ballot in ballots))


class DashboardBallotTests(TestCase):

    fixtures = ['after_round_4.json']

    def setUp(self):
        self.tournament = Tournament.objects.first()
        self.ballots = list(BallotSubmission.objects.filter(
            debate__round=self.tournament.current_round, confirmed=True,
        ).order_by('pk'))
        self.user = get_user_model().objects.create_user('dashboard-admin', is_superuser=True)
        self.client.force_login(self.user)
        self.url = reverse_tournament('tournament-admin-home', self.tournament)

    def test_ballot_action_queries_do_not_grow_with_log_entries(self):
        ActionLogEntry.objects.filter(tournament=self.tournament).delete()
        self.assertEqual(self.client.get(self.url).status_code, 200)  # Warm template and preference caches.
        expected_matchups = []
        query_counts = []
        for ballot in self.ballots[:3]:
            ActionLogEntry.objects.create(
                tournament=self.tournament, user=self.user, content_object=ballot,
                type=ActionLogEntry.ActionType.BALLOT_CREATE,
            )
            expected_matchups.insert(0, ballot.debate.matchup)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            actions = json.loads(response.context['initialActions'])
            self.assertEqual([action['param'] for action in actions], expected_matchups)
            query_counts.append(len(queries))

        self.assertEqual(query_counts, [query_counts[0]] * 3)


class DashboardScheduleTests(TestCase):

    fixtures = ['after_round_4.json']

    def setUp(self):
        self.tournament = Tournament.objects.first()
        self.round = self.tournament.round_set.get(seq=1)

        # Fix the current time so that "today" can't change during a test
        now = patch('django.utils.timezone.now', return_value=timezone.make_aware(datetime(2026, 8, 15, 12)))
        now.start()
        self.addCleanup(now.stop)
        self.today = timezone.localdate()
        user = get_user_model().objects.create_user('dashboard-admin', is_superuser=True)
        self.client.force_login(user)
        self.url = reverse_tournament('tournament-admin-home', self.tournament)

    def at(self, hour, minute=0, days=0):
        return timezone.make_aware(datetime.combine(self.today + timedelta(days=days), time(hour, minute)))

    def create_event(self, start_time, end_time=None, title='', type=ScheduleEvent.Types.OTHER, round=None,
                     tournament=None):
        return ScheduleEvent.objects.create(
            tournament=tournament or self.tournament, type=type, title=title,
            start_time=start_time, end_time=end_time, round=round,
        )

    def get_dashboard(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response

    def get_schedule(self):
        return self.get_dashboard().context['schedule_events']

    def test_lists_todays_events_in_chronological_order(self):
        lunch = self.create_event(self.at(12), self.at(13), title='Lunch')
        briefing = self.create_event(self.at(9), title='Briefing')
        debate = self.create_event(self.at(10), self.at(11), title='Debates')
        self.create_event(self.at(9, days=-1), self.at(10, days=-1), title='Yesterday')
        self.create_event(self.at(9, days=1), title='Tomorrow')

        self.assertEqual([event['id'] for event in self.get_schedule()], [briefing.pk, debate.pk, lunch.pk])

    def test_includes_events_continuing_from_earlier_days(self):
        overnight = self.create_event(self.at(22, days=-1), self.at(1), title='Socials')
        self.create_event(self.at(20, days=-1), self.at(0), title='Ended at midnight')
        self.create_event(self.at(23, days=-1), title='No end time')

        self.assertEqual([event['id'] for event in self.get_schedule()], [overnight.pk])

    def test_excludes_events_of_other_tournaments(self):
        other = Tournament.objects.create(slug='other', name='Other tournament')
        self.create_event(self.at(9), title='Other briefing', tournament=other)

        self.assertEqual(self.get_schedule(), [])

    def test_serializes_event_details(self):
        self.create_event(self.at(10), self.at(11), type=ScheduleEvent.Types.DEBATE, round=self.round)
        self.create_event(self.at(18), self.at(2, days=1), title='Socials')

        debate, socials = self.get_schedule()

        self.assertEqual(debate['title'], 'Debate')
        self.assertEqual(debate['round'], {'name': self.round.name, 'abbreviation': self.round.abbreviation})
        self.assertEqual(debate['start'], formats.time_format(self.at(10), format='TIME_FORMAT', use_l10n=True))
        self.assertEqual(debate['end'], formats.time_format(self.at(11), format='TIME_FORMAT', use_l10n=True))

        # Times on other days include the date
        self.assertEqual(socials['title'], 'Socials')
        self.assertIsNone(socials['round'])
        self.assertEqual(socials['end'], formats.date_format(
            timezone.localtime(self.at(2, days=1)), format='DATETIME_FORMAT', use_l10n=True))

    def test_event_without_end_time(self):
        self.create_event(self.at(9), type=ScheduleEvent.Types.BRIEFING)

        event, = self.get_schedule()
        self.assertEqual(event['title'], 'Briefing')
        self.assertIsNone(event['end'])

    def test_schedule_hidden_without_permission(self):
        self.create_event(self.at(9), title='Briefing')
        user = get_user_model().objects.create_user('dashboard-viewer')
        self.client.force_login(user)

        response = self.get_dashboard()

        self.assertEqual(response.context['schedule_events'], [])
        permissions = json.loads(response.context['overview_permissions'])
        self.assertFalse(permissions['schedule'])
        self.assertFalse(permissions['editSchedule'])

    def test_schedule_shown_with_view_permission(self):
        briefing = self.create_event(self.at(9), title='Briefing')
        user = get_user_model().objects.create_user('dashboard-viewer')
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.VIEW_EVENTS)
        self.client.force_login(user)

        response = self.get_dashboard()

        self.assertEqual([event['id'] for event in response.context['schedule_events']], [briefing.pk])
        permissions = json.loads(response.context['overview_permissions'])
        self.assertTrue(permissions['schedule'])
        self.assertFalse(permissions['editSchedule'])

    def test_schedule_shown_with_edit_permission(self):
        briefing = self.create_event(self.at(9), title='Briefing')
        user = get_user_model().objects.create_user('dashboard-editor')
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.EDIT_EVENTS)
        self.client.force_login(user)

        response = self.get_dashboard()

        self.assertEqual([event['id'] for event in response.context['schedule_events']], [briefing.pk])
        permissions = json.loads(response.context['overview_permissions'])
        self.assertTrue(permissions['schedule'])
        self.assertTrue(permissions['editSchedule'])

    def test_schedule_links_to_schedule_editor(self):
        response = self.get_dashboard()

        self.assertContains(response, reverse_tournament('tournament-set-schedule', self.tournament))
        permissions = json.loads(response.context['overview_permissions'])
        self.assertTrue(permissions['schedule'])
        self.assertTrue(permissions['editSchedule'])

    def test_schedule_data_is_safely_embedded(self):
        self.create_event(self.at(9), title='</script><script>alert(1)</script>')

        response = self.get_dashboard()

        self.assertNotContains(response, '</script><script>alert(1)</script>')
        self.assertContains(response, r'\u003C/script\u003E\u003Cscript\u003E')
