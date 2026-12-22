from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import RequestFactory, TransactionTestCase

from adjallocation.models import DebateAdjudicator
from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from motions.models import Motion, RoundMotion
from participants.models import Adjudicator, Team
from results.forms import SingleEliminationBallotSetForm
from results.models import BallotSubmission
from results.views import BasePublicNewBallotSetView
from tournaments.models import Round, Tournament


class AutomaticBallotMergeTests(TransactionTestCase):
    def setUp(self):
        tournament = Tournament.objects.create(name='Automatic merge', slug='automatic-merge')
        tournament.preferences['debate_rules__teams_in_debate'] = 2
        tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        tournament.preferences['data_entry__disable_ballot_confirms'] = True
        round = Round.objects.create(tournament=tournament, seq=1, name='Round 1', abbreviation='R1')
        motion = Motion.objects.create(tournament=tournament, text='The round motion', reference='Motion')
        self.round_motion = RoundMotion.objects.create(round=round, motion=motion)
        self.debate = Debate.objects.create(round=round, sides_confirmed=True)
        for side in (DebateSide.AFF, DebateSide.NEG):
            team = Team.objects.create(tournament=tournament, reference=f'Team {side}')
            DebateTeam.objects.create(debate=self.debate, team=team, side=side)

        self.adjudicators = []
        for role in (DebateAdjudicator.TYPE_CHAIR, DebateAdjudicator.TYPE_PANEL):
            adjudicator = Adjudicator.objects.create(tournament=tournament, name=role)
            DebateAdjudicator.objects.create(debate=self.debate, adjudicator=adjudicator, type=role)
            self.adjudicators.append(adjudicator.pk)

    def save_individual_ballot(self, adjudicator_id, winner=DebateSide.AFF):
        view = BasePublicNewBallotSetView()
        view.request = RequestFactory().post('/')
        view.debate = Debate.objects.get(pk=self.debate.pk)
        view._tournament_from_url = view.debate.round.tournament
        ballot = BallotSubmission(
            debate=view.debate, participant_submitter_id=adjudicator_id, single_adj=True,
            submitter_type=BallotSubmission.Submitter.PUBLIC,
        )
        form = SingleEliminationBallotSetForm(ballot, tabroom=False, data={
            'advancing': [str(int(winner))],
            'debate_result_status': Debate.STATUS_DRAFT,
            'motion': self.round_motion.pk,
        })
        self.assertTrue(form.is_valid(), form.errors)
        view.ballotsub = form.save()
        return view

    @patch('results.forms.broadcast_results')
    @patch('results.views.broadcast_results')
    def test_overlapping_submissions_merge_and_broadcast_once(self, broadcast_merge, broadcast_individual):
        both_saved = Barrier(2, timeout=10)

        def submit(adjudicator_id):
            try:
                view = self.save_individual_ballot(adjudicator_id)
                both_saved.wait()
                view.postprocess_result()
                return view.ballotsub.pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            individual_ids = sorted(pool.map(submit, self.adjudicators, timeout=20))

        ballots = self.debate.ballotsubmission_set
        self.assertCountEqual(ballots.filter(single_adj=True).values_list('pk', flat=True), individual_ids)
        merged = ballots.get(single_adj=False)
        self.assertTrue(merged.confirmed)
        self.assertEqual(merged.motion_id, self.round_motion.motion_id)
        self.assertEqual(merged.teamscorebyadj_set.filter(win=True).count(), 2)
        self.assertEqual(broadcast_individual.call_count, 2)
        broadcast_merge.assert_called_once_with(merged, self.debate)

        corrected = self.save_individual_ballot(self.adjudicators[0], winner=DebateSide.NEG)
        corrected.postprocess_result()
        new_merge = ballots.get(confirmed=True)
        self.assertGreater(new_merge.version, corrected.ballotsub.version)
        self.assertTrue(new_merge.teamscorebyadj_set.filter(
            debate_adjudicator__adjudicator_id=self.adjudicators[0], debate_team__side=DebateSide.NEG, win=True,
        ).exists())
        self.assertEqual(ballots.filter(single_adj=False).count(), 2)
        self.assertEqual(broadcast_merge.call_count, 2)

    @patch('results.forms.broadcast_results')
    @patch('results.views.broadcast_results')
    def test_failed_merge_leaves_individual_ballots_available_for_retry(self, broadcast_merge, _):
        first = self.save_individual_ballot(self.adjudicators[0])
        first.postprocess_result()
        broadcast_merge.assert_not_called()
        second = self.save_individual_ballot(self.adjudicators[1])

        with patch('results.confirmation.merge_motion_vetos', side_effect=RuntimeError('Could not save the merge')):
            with self.assertRaisesMessage(RuntimeError, 'Could not save the merge'):
                second.postprocess_result()

        ballots = self.debate.ballotsubmission_set
        self.assertCountEqual(ballots.values_list('pk', flat=True), [first.ballotsub.pk, second.ballotsub.pk])
        broadcast_merge.assert_not_called()
        second.postprocess_result()
        merged = ballots.get(confirmed=True)
        broadcast_merge.assert_called_once_with(merged, self.debate)
