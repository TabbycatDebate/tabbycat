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

    def test_zero_weight_round_is_ignored(self):
        round = self.tournament.round_set.get(abbreviation='R1')
        round.weight = 0
        round.save()
        TeamScore.objects.filter(debate_team__debate__round=round).update(points=1)
        with_zero_weight_round = self.get_thresholds()
        round.delete()
        self.assertEqual(with_zero_weight_round, self.get_thresholds())
