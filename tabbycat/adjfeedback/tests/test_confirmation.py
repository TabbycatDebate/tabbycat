from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

from django.db import connection, connections, IntegrityError, transaction
from django.test import TransactionTestCase

from adjallocation.models import DebateAdjudicator
from adjfeedback.models import AdjudicatorFeedback
from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from participants.models import Adjudicator, Team
from tournaments.models import Round, Tournament


class FeedbackConfirmationTests(TransactionTestCase):
    def setUp(self):
        self.tournament = Tournament.objects.create(name='Feedback confirmation', slug='feedback-confirmation')
        round = Round.objects.create(tournament=self.tournament, seq=1, name='Round 1', abbreviation='R1')
        debate = Debate.objects.create(round=round)
        team = Team.objects.create(tournament=self.tournament, reference='Team')
        self.team = DebateTeam.objects.create(debate=debate, team=team, side=DebateSide.AFF)
        self.chair = Adjudicator.objects.create(tournament=self.tournament, name='Chair')
        self.panellist = Adjudicator.objects.create(tournament=self.tournament, name='Panellist')
        DebateAdjudicator.objects.create(debate=debate, adjudicator=self.chair, type=DebateAdjudicator.TYPE_CHAIR)
        self.panel_source = DebateAdjudicator.objects.create(
            debate=debate, adjudicator=self.panellist, type=DebateAdjudicator.TYPE_PANEL,
        )

    def save_feedback(self, adjudicator_id, confirmed=True, **source):
        return AdjudicatorFeedback.objects.create(
            adjudicator_id=adjudicator_id, score=4, confirmed=confirmed,
            submitter_type=AdjudicatorFeedback.Submitter.PUBLIC, **source,
        )

    def save_overlapping_feedback(self, first_recipient, second_recipient, **source):
        backend_pid = Queue()

        def save_second():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    backend_pid.put(cursor.fetchone()[0])
                return self.save_feedback(second_recipient, **source)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                first = self.save_feedback(first_recipient, **source)
                pending = executor.submit(save_second)
                pid = backend_pid.get(timeout=10)
                deadline = monotonic() + 10
                with connection.cursor() as cursor:
                    while not pending.done() and monotonic() < deadline:
                        cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [pid])
                        if cursor.fetchone()[0]:
                            break
                        sleep(0.025)
                    else:
                        self.fail('The second feedback save did not wait for the first transaction')
            second = pending.result(timeout=10)
        return first, second

    def test_orallist_confirmation_replaces_another_recipient(self):
        self.tournament.preferences['feedback__feedback_from_teams'] = 'orallist'
        first, second = self.save_overlapping_feedback(self.chair.pk, self.panellist.pk, source_team_id=self.team.pk)
        first.refresh_from_db()
        self.assertFalse(first.confirmed)
        self.assertTrue(second.confirmed)
        self.assertEqual((first.version, second.version), (1, 1))

    def test_adjudicator_feedback_versions_increment_concurrently(self):
        first, second = self.save_overlapping_feedback(self.chair.pk, self.chair.pk, source_adjudicator_id=self.panel_source.pk)
        first.refresh_from_db()
        self.assertFalse(first.confirmed)
        self.assertTrue(second.confirmed)
        self.assertEqual((first.version, second.version), (1, 2))

    def test_non_orallist_feedback_keeps_both_recipients_confirmed(self):
        self.tournament.preferences['feedback__feedback_from_teams'] = 'all-voting-adjs-allowed'
        first, second = self.save_overlapping_feedback(self.chair.pk, self.panellist.pk, source_team_id=self.team.pk)
        first.refresh_from_db()
        self.assertTrue(first.confirmed)
        self.assertTrue(second.confirmed)

    def test_failed_replacement_keeps_previous_confirmation(self):
        first = self.save_feedback(self.chair.pk, source_team_id=self.team.pk)
        replacement = self.save_feedback(self.chair.pk, confirmed=False, source_team_id=self.team.pk)
        replacement.confirmed = True
        replacement.score = None
        with self.assertRaises(IntegrityError):
            replacement.save()
        first.refresh_from_db()
        self.assertTrue(first.confirmed)
