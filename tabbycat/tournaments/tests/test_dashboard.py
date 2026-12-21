import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from actionlog.models import ActionLogEntry
from adjfeedback.models import AdjudicatorBaseScoreHistory
from draw.models import Debate
from participants.models import Adjudicator
from results.models import BallotSubmission
from tournaments.models import Round, Tournament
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
        self.round = self.tournament.current_round
        self.ballots = list(BallotSubmission.objects.filter(
            debate__round=self.round, confirmed=True,
        ).order_by('pk'))
        timestamp = timezone.now()
        for index, ballot in enumerate(self.ballots):
            BallotSubmission.objects.filter(pk=ballot.pk).update(
                timestamp=timestamp + timedelta(seconds=index),
            )
        self.expected_ids = [ballot.pk for ballot in reversed(self.ballots[-10:])]
        self.user = get_user_model().objects.create_user('dashboard-admin', is_superuser=True)
        self.client.force_login(self.user)
        self.url = reverse_tournament('tournament-admin-home', self.tournament)

    def get_ballots(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.context['initialBallots'])

    def get_ballots_with_concurrent_change(self, change):
        changed = False

        def execute(execute, sql, params, many, context):
            nonlocal changed
            result = execute(sql, params, many, context)
            if not changed and 'results_ballotsubmission' in sql and 'LIMIT 10' in sql:
                # Interleave a write after the recent-results SELECT, before
                # subsequent queries can reselect debates or confirmed ballots.
                changed = True
                change()
            return result

        with connection.execute_wrapper(execute):
            ballots = self.get_ballots()
        self.assertTrue(changed, 'The recent-results query was not intercepted')
        return ballots

    def test_latest_ten_confirmed_ballots_in_current_round(self):
        self.assertEqual([ballot['id'] for ballot in self.get_ballots()], self.expected_ids)

    def test_no_confirmed_ballots(self):
        BallotSubmission.objects.filter(debate__round=self.round).update(confirmed=False)

        self.assertEqual(self.get_ballots(), [])

    def test_ballot_action_queries_do_not_grow_with_log_entries(self):
        ActionLogEntry.objects.filter(tournament=self.tournament).delete()
        self.get_ballots()  # Warm template and preference caches.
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

    def test_confirmation_during_loading_keeps_selected_ballots(self):
        incoming = self.ballots[0]
        BallotSubmission.objects.filter(pk=incoming.pk).update(
            confirmed=False, timestamp=timezone.now() + timedelta(days=1),
        )

        ballots = self.get_ballots_with_concurrent_change(
            lambda: BallotSubmission.objects.filter(pk=incoming.pk).update(confirmed=True),
        )

        self.assertEqual([ballot['id'] for ballot in ballots], self.expected_ids)
        self.assertEqual(self.get_ballots()[0]['id'], incoming.pk)

    def test_unconfirmation_during_loading_keeps_selected_ballots(self):
        outgoing_id = self.expected_ids[0]

        ballots = self.get_ballots_with_concurrent_change(
            lambda: BallotSubmission.objects.filter(pk=outgoing_id).update(confirmed=False),
        )

        self.assertEqual([ballot['id'] for ballot in ballots], self.expected_ids)
        self.assertTrue(ballots[0]['confirmed'])
        self.assertNotIn(outgoing_id, [ballot['id'] for ballot in self.get_ballots()])
