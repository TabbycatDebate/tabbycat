from unittest.mock import patch

from django.test import TestCase

from breakqual.utils import calculate_live_thresholds
from results.models import TeamScore
from utils.tests import CompletedTournamentTestMixin


class LiveThresholdsTests(CompletedTournamentTestMixin, TestCase):

    def get_thresholds(self):
        round = self.tournament.round_set.get(abbreviation='R4')
        return [calculate_live_thresholds(self.tournament.breakcategory_set.get(slug=slug), self.tournament, round)
            for slug in ('open', 'esl')]

    def test_round_sequence_not_starting_at_one(self):
        expected = self.get_thresholds()
        for round in self.tournament.round_set.order_by('-seq'):
            round.seq += 1
            round.save()
        self.assertEqual(self.get_thresholds(), expected)

    def test_weighted_round_counts_as_several_rounds(self):
        rounds = self.tournament.prelim_rounds()
        total_rounds = rounds.count()
        rounds.filter(abbreviation='R1').update(weight=2)
        rounds.filter(abbreviation='R4').update(weight=3)
        with patch('breakqual.utils.liveness_twoteam', return_value=(0, 0)) as liveness:
            self.get_thresholds()
        for call in liveness.call_args_list:
            _, current_round, _, _, counted_rounds, _ = call.args
            self.assertEqual(counted_rounds, total_rounds + 3)
            # R1 to R3 are done, and R4 is still to come with its full weight
            self.assertEqual(current_round, 5)

    def test_zero_weight_round_is_ignored(self):
        round = self.tournament.round_set.get(abbreviation='R1')
        round.weight = 0
        round.save()
        TeamScore.objects.filter(debate_team__debate__round=round).update(points=1)
        with_zero_weight_round = self.get_thresholds()
        round.delete()
        self.assertEqual(with_zero_weight_round, self.get_thresholds())
