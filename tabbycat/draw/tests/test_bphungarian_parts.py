import unittest

from .utils import TestTeam
from ..generator.bphungarian import BPHungarianDrawGenerator

DUMMY_TEAMS = [TestTeam(1, 'A', side_history=[0, 0, 0, 0]),
               TestTeam(2, 'B', side_history=[0, 0, 0, 0]),
               TestTeam(3, 'C', side_history=[0, 0, 0, 0]),
               TestTeam(4, 'D', side_history=[0, 0, 0, 0])]


class TestDefineRooms(unittest.TestCase):
    """Tests the `_define_rooms_*` functions of BPHungarianDrawGenerator."""

    testdata = dict()
    anywhere = dict()
    one_room = dict()
    testdata[1] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    anywhere[1] = [(11, {8, 9, 10, 11}), (7, {4, 5, 6, 7}), (3, {0, 1, 2, 3})]
    one_room[1] = [(11, {8, 9, 10, 11}), (7, {4, 5, 6, 7}), (3, {0, 1, 2, 3})]
    testdata[2] = [3, 3, 2, 2, 2, 2, 1, 1, 1, 1, 0, 0]
    anywhere[2] = [(3, {3, 2}), (2, {2, 1}), (1, {1, 0})]
    one_room[2] = [(3, {3, 2}), (2, {2, 1}), (1, {1, 0})]
    testdata[3] = [4, 4, 4, 3, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 0]
    anywhere[3] = [(4, {4, 3}), (3, {3}), (2, {2, 1}), (2, {2, 1}), (2, {2, 1}), (1, {1, 0})]
    one_room[3] = [(4, {4, 3}), (3, {3}), (2, {2}), (2, {2}), (2, {2, 1}), (1, {1, 0})]
    testdata[4] = [4, 3, 2, 2, 2, 2, 2, 2, 0, 0, 0, 0]
    anywhere[4] = [(4, {4, 3, 2}), (2, {2}), (0, {0})]
    one_room[4] = [(4, {4, 3, 2}), (2, {2}), (0, {0})]
    testdata[5] = [7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 6, 6, 6, 6, 6]
    anywhere[5] = [(7, {7, 6}), (7, {7, 6}), (7, {7, 6}), (6, {6})]
    one_room[5] = [(7, {7}), (7, {7}), (7, {7, 6}), (6, {6})]

    def _test_define_rooms(self, method, expected):
        generator = BPHungarianDrawGenerator(DUMMY_TEAMS, pullup=method)
        for key in self.testdata.keys():
            with self.subTest(case=key):
                result = generator.define_rooms(self.testdata[key])
                for (al, ab), (el, eb) in zip(result, expected[key]):
                    self.assertEqual(al, el)
                    self.assertCountEqual(ab, eb)

    def test_pullup_anywhere(self):
        self._test_define_rooms("anywhere", self.anywhere)

    def test_pullup_one_room(self):
        self._test_define_rooms("one_room", self.one_room)


class TestPullupPenalty(unittest.TestCase):
    """Tests pull-up penalty in the BP Hungarian cost matrix."""

    def test_pullup_penalty_in_cost_matrix(self):
        teams = [
            TestTeam(1, 'A', points=3, npullups=0, side_history=[0, 0, 0, 0]),
            TestTeam(2, 'B', points=2, npullups=0, side_history=[0, 0, 0, 0]),
            TestTeam(3, 'C', points=2, npullups=1, side_history=[0, 0, 0, 0]),
            TestTeam(4, 'D', points=2, npullups=1, side_history=[0, 0, 0, 0]),
        ]
        generator = BPHungarianDrawGenerator(teams, pullup_penalty=100, position_cost='simple', exponent=1)
        rooms = [(3, {3, 2})]
        costs = generator.generate_cost_matrix(rooms)
        # Team already in the bracket incurs no pull-up penalty
        for col in range(4):
            self.assertEqual(costs[0][col], 0)
        # Among pull-up candidates, cost scales with npullups
        self.assertEqual(costs[1][0] + 100, costs[2][0])
        self.assertEqual(costs[2][0], costs[3][0])

    def test_no_pullup_penalty_when_disabled(self):
        teams = [
            TestTeam(1, 'A', points=2, npullups=0, side_history=[0, 0, 0, 0]),
            TestTeam(2, 'B', points=2, npullups=1, side_history=[0, 0, 0, 0]),
            TestTeam(3, 'C', points=2, npullups=0, side_history=[0, 0, 0, 0]),
            TestTeam(4, 'D', points=2, npullups=0, side_history=[0, 0, 0, 0]),
        ]
        generator = BPHungarianDrawGenerator(teams, pullup_penalty=0, position_cost='simple', exponent=1)
        rooms = [(3, {3, 2})]
        costs = generator.generate_cost_matrix(rooms)
        self.assertEqual(costs[0], costs[1])


class TestSwingTeamPlacement(unittest.TestCase):
    def test_swing_teams_are_reserved_to_the_lowest_rooms(self):
        regular = [TestTeam(i, 'A', points=p, side_history=[0, 0, 0, 0])
            for i, p in enumerate([6, 6, 6, 5, 4, 4, 2, 1, 0])]
        swings = [TestTeam(i, 'S', points=9, is_swing=True, side_history=[0, 0, 0, 0])
            for i in range(9, 16)]
        teams = regular + swings

        for method in ['anywhere', 'one_room']:
            with self.subTest(pullup=method):
                draw = BPHungarianDrawGenerator(teams, pullup=method,
                    swing_teams_in_bottom_brackets=True).generate()

                self.assertCountEqual([team for room in draw for team in room.teams], teams)
                self.assertCountEqual([team for room in draw[:2] for team in room.teams], regular[:-1])
                self.assertCountEqual([team for room in draw[2:] for team in room.teams], swings + regular[-1:])
                self.assertTrue(any('pullup' in draw[0].get_team_flags(team) for team in draw[0].teams))
                for room in draw[2:]:
                    for team in room.teams:
                        self.assertNotIn('pullup', room.get_team_flags(team))
                self.assertEqual([team.points for team in swings], [9] * len(swings))

    def test_swing_team_points_determine_placement_by_default(self):
        teams = [TestTeam(i, 'A', points=3 if i < 4 else 0, is_swing=i == 0,
            side_history=[0, 0, 0, 0]) for i in range(8)]

        draw = BPHungarianDrawGenerator(teams).generate()

        self.assertIn(teams[0], draw[0].teams)

    def test_draw_with_only_swing_teams(self):
        teams = [TestTeam(i, 'S', points=i, is_swing=True, side_history=[0, 0, 0, 0]) for i in range(4)]

        draw = BPHungarianDrawGenerator(teams, swing_teams_in_bottom_brackets=True).generate()

        self.assertEqual(len(draw), 1)
        self.assertCountEqual(draw[0].teams, teams)
        self.assertTrue(all(not draw[0].get_team_flags(team) for team in teams))
