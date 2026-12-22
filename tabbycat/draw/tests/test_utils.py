import unittest

from django.test import TestCase

from draw.models import Debate, DebateTeam
from draw.prefetch import populate_team_pair_history
from draw.utils import opposite_side
from participants.models import Team
from tournaments.models import Round, Tournament


class TestOppositeSide(unittest.TestCase):
    """Tests the opposite_side function."""

    def test_opposite_side(self):
        cases = (
            (0, 2, 1),
            (1, 2, 0),
            (0, 4, 3),
            (1, 4, 2),
            (2, 4, 1),
            (3, 4, 0),
        )
        for side, teams_in_debate, expected in cases:
            with self.subTest(side=side, teams_in_debate=teams_in_debate):
                self.assertEqual(opposite_side(side, teams_in_debate), expected)

    def test_involution(self):
        for teams_in_debate in (2, 4):
            for side in range(teams_in_debate):
                with self.subTest(side=side, teams_in_debate=teams_in_debate):
                    result = opposite_side(opposite_side(side, teams_in_debate), teams_in_debate)
                    self.assertEqual(result, side)


class TeamPairHistoryTests(TestCase):
    def test_bulk_history_matches_the_per_pair_count(self):
        tournament = Tournament.objects.create(slug='history')
        first, second, third = [Team.objects.create(tournament=tournament, reference=str(i)) for i in range(3)]
        for seq, teams in enumerate(((first, second), (second, first), (first, third)), start=1):
            round = Round.objects.create(tournament=tournament, seq=seq)
            debate = Debate.objects.create(round=round)
            for side, team in enumerate(teams):
                DebateTeam.objects.create(debate=debate, team=team, side=side)

        with self.assertNumQueries(1):
            populate_team_pair_history([first, second, third])
            self.assertEqual(first.seen(second), 2)
            self.assertEqual(second.seen(first), 2)
            self.assertEqual(first.seen(third), 1)
            self.assertEqual(second.seen(third), 0)
        self.assertEqual(first.seen(second, before_round=2), 1)
