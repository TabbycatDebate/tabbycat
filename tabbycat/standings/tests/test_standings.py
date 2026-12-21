import logging
from types import SimpleNamespace

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from adjallocation.models import DebateAdjudicator
from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from participants.models import Adjudicator, Institution, Speaker, Team
from results.models import BallotSubmission, SpeakerScore, TeamScore
from tournaments.models import Round, Tournament
from utils.tests import suppress_logs
from venues.models import Venue

from ..base import Standings, StandingsError
from ..ranking import BasicRankAnnotator
from ..teams import TeamStandingsGenerator


class TestNoneMetricOrdering(SimpleTestCase):

    class Instance:
        _meta = SimpleNamespace(verbose_name='instance')

        def __init__(self, id):
            self.id = id

    def test_none_can_sort_and_rank_below_zero(self):
        none_instance = self.Instance(1)
        zero_instance = self.Instance(2)
        standings = Standings([none_instance, zero_instance])
        standings.record_added_metric(
            'progress',
            'progress',
            'Prog',
            None,
            ascending=False,
            none_is_lowest=True,
        )
        standings.add_metric(none_instance, 'progress', None)
        standings.add_metric(zero_instance, 'progress', 0)

        standings.sort(('progress',))
        BasicRankAnnotator(('progress',)).run(standings)

        self.assertEqual(standings.get_instance_list(), [zero_instance, none_instance])
        self.assertEqual(standings.get_standing(zero_instance).rankings['rank'], (1, False))
        self.assertEqual(standings.get_standing(none_instance).rankings['rank'], (2, False))


class TestEmptyEliminationStandings(TestCase):

    def test_empty_queryset_with_tournament_context(self):
        tournament = Tournament.objects.create(name="Empty elimination standings", slug="empty-elimination")
        for metrics, extra_metrics in ((('elim_progress',), ()), (('points',), ('elim_progress',))):
            with self.subTest(metrics=metrics):
                generator = TeamStandingsGenerator(metrics, ('rank',), extra_metrics)
                standings = generator.generate(tournament.team_set.all(), tournament=tournament)
                self.assertEqual(len(standings), 0)
                self.assertIn('elim_progress', standings.metric_keys)

    def test_empty_queryset_with_round_context(self):
        tournament = Tournament.objects.create(name="Empty round standings", slug="empty-round")
        round = Round.objects.create(tournament=tournament, seq=1)
        generator = TeamStandingsGenerator(('elim_progress',), ('rank',))
        standings = generator.generate(tournament.team_set.all(), round=round)
        self.assertEqual(len(standings), 0)
        self.assertIn('elim_progress', standings.metric_keys)


class TestTrivialStandings(TestCase):
    """Tests cases with just two teams and two rounds.

    Mostly intended to check that it doesn't crash under lots of different
    configurations, rather than check the results of the ordering or aggregation
    functions themselves."""

    def setUp(self):
        self.tournament = Tournament.objects.create(slug="trivialstandingstest", name="Trivial standings test")
        self.team1 = Team.objects.create(tournament=self.tournament, reference="1", use_institution_prefix=False)
        self.team2 = Team.objects.create(tournament=self.tournament, reference="2", use_institution_prefix=False)
        adj = Adjudicator.objects.create(tournament=self.tournament, name="Adjudicator")
        for i in [1, 2]:
            rd = Round.objects.create(tournament=self.tournament, seq=i, schedule_group=i)
            debate = Debate.objects.create(round=rd, flags=['pullup'])
            dt1 = DebateTeam.objects.create(debate=debate, team=self.team1, side=DebateSide.AFF, flags=['pullup'])
            dt2 = DebateTeam.objects.create(debate=debate, team=self.team2, side=DebateSide.NEG)
            DebateAdjudicator.objects.create(debate=debate, adjudicator=adj, type=DebateAdjudicator.TYPE_CHAIR)
            ballotsub = BallotSubmission.objects.create(debate=debate, confirmed=True)
            TeamScore.objects.create(debate_team=dt1, ballot_submission=ballotsub,
                margin=+2*i, points=1, score=100+i, win=True,  votes_given=1, votes_possible=1)
            TeamScore.objects.create(debate_team=dt2, ballot_submission=ballotsub,
                margin=-2*i, points=0, score=100-i, win=False, votes_given=0, votes_possible=1)

    def tearDown(self):
        DebateTeam.objects.filter(team__tournament=self.tournament).delete()
        self.tournament.delete()

    def get_standings(self, generator):
        with suppress_logs('standings.metrics', logging.INFO):
            standings = generator.generate(self.tournament.team_set.all(), tournament=self.tournament)
        return standings

    def set_up_speaker_scores(self, position):
        speaker1 = Speaker.objects.create(team=self.team1, name="Speaker 1")
        speaker2 = Speaker.objects.create(team=self.team2, name="Speaker 2")
        for i in [1, 2]:
            rd = Round.objects.get(tournament=self.tournament, seq=i, schedule_group=i)
            dt1 = DebateTeam.objects.get(debate__round=rd, team=self.team1)
            dt2 = DebateTeam.objects.get(debate__round=rd, team=self.team2)
            ballotsub = BallotSubmission.objects.get(debate__round=rd)
            SpeakerScore.objects.create(debate_team=dt1, ballot_submission=ballotsub,
                speaker=speaker1, position=position, score=100+i)
            SpeakerScore.objects.create(debate_team=dt2, ballot_submission=ballotsub,
                speaker=speaker2, position=position, score=100-i)

    def _base_metric_test(self, metrics):
        generator = TeamStandingsGenerator(metrics.keys(), ())
        standings = self.get_standings(generator)
        for mkey, mvalues in metrics.items():
            if isinstance(mvalues, dict):
                key, values = next(iter(mvalues.items()))
            else:
                key, values = mkey, mvalues
            self.assertEqual(standings.get_standing(self.team1).metrics[key], values[0])
            self.assertEqual(standings.get_standing(self.team2).metrics[key], values[1])

    def test_nothing(self):
        # just test that it does not crash
        generator = TeamStandingsGenerator((), ())
        generator.generate(self.tournament.team_set.all(), tournament=self.tournament)

    def test_no_metrics(self):
        generator = TeamStandingsGenerator((), ('rank', 'subrank'))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, True))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (1, True))
        self.assertEqual(standings.get_standing(self.team1).rankings['subrank'], (1, True))
        self.assertEqual(standings.get_standing(self.team2).rankings['subrank'], (1, True))

    def test_only_extra_metrics(self):
        generator = TeamStandingsGenerator((), ('rank', 'subrank'), extra_metrics=('points',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, True))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (1, True))
        self.assertEqual(standings.get_standing(self.team1).rankings['subrank'], (1, True))
        self.assertEqual(standings.get_standing(self.team2).rankings['subrank'], (1, True))

    def test_no_rankings(self):
        self._base_metric_test({'points': [2, 0]})

    def test_wins(self):
        self._base_metric_test({'wins': [2, 0]})

    def test_speaks_sum(self):
        self._base_metric_test({'speaks_sum': [203, 197]})

    def test_speaks_avg(self):
        self._base_metric_test({'speaks_avg': [101.5, 98.5]})

    def test_speaks_ind_avg(self):
        self.set_up_speaker_scores(1)
        self._base_metric_test({'speaks_ind_avg': [101.5, 98.5]})

    def test_speaks_stddev(self):
        self._base_metric_test({'speaks_stddev': [.5, .5]})

    def test_score_metrics_ignore_float_noise(self):
        for team, score in ((self.team1, 75.1), (self.team2, 75.1 + 1e-12)):
            TeamScore.objects.filter(debate_team__team=team).update(score=score, margin=score)
        for metric in ('speaks_sum', 'speaks_avg', 'speaks_stddev', 'margin_sum', 'margin_avg', 'draw_strength_speaks'):
            with self.subTest(metric=metric):
                standings = self.get_standings(TeamStandingsGenerator((metric,), ('rank',)))
                for team in (self.team1, self.team2):
                    self.assertEqual(standings.get_standing(team).rankings['rank'], (1, True))

    def test_individual_score_average_ignores_float_noise(self):
        self.set_up_speaker_scores(1)
        for team, score in ((self.team1, 75.1), (self.team2, 75.1 + 1e-12)):
            SpeakerScore.objects.filter(debate_team__team=team).update(score=score)
        standings = self.get_standings(TeamStandingsGenerator(('speaks_ind_avg',), ('rank',)))
        for team in (self.team1, self.team2):
            self.assertEqual(standings.get_standing(team).rankings['rank'], (1, True))

    def test_score_average_preserves_sub_display_differences(self):
        TeamScore.objects.filter(debate_team__team=self.team1).update(score=75)
        TeamScore.objects.filter(debate_team__team=self.team2).update(score=75 + .1 / 30)
        standings = self.get_standings(TeamStandingsGenerator(('speaks_avg',), ('rank',)))
        first, second = [standings.get_standing(team) for team in (self.team1, self.team2)]
        self.assertEqual(format(first.metrics['speaks_avg'], '.2f'), format(second.metrics['speaks_avg'], '.2f'))
        self.assertEqual(first.rankings['rank'], (2, False))
        self.assertEqual(second.rankings['rank'], (1, False))

    def test_draw_strength(self):
        # losing team has faced winning team twice, so draw strength is 2 * 2 = 4
        self._base_metric_test({'draw_strength': [0, 4]})

    def test_draw_strength_speaks(self):
        # teams have faced each other twice, so draw strength is twice opponent's score
        self._base_metric_test({'draw_strength_speaks': [394, 406]})

    def test_margin_sum(self):
        self._base_metric_test({'margin_sum': [6, -6]})

    def test_margin_avg(self):
        self._base_metric_test({'margin_avg': [3, -3]})

    def test_num_adjs(self):
        # normalized to 3 adjs per debate, so the winning team has 6 adjudicators
        self._base_metric_test({'num_adjs': [6, 0]})

    def test_wbw_not_tied(self):
        self._base_metric_test({'points': [2, 0], 'wbw': {'wbw1': ['n/a', 'n/a']}})

    def test_wbw_first(self):
        # tests wbw when it appears as the first metric
        self._base_metric_test({'wbw': {'wbw1': [2, 0]}})

    def test_wbw_tied(self):
        # firsts should be 0 for both teams as only applicable in BP, so is a tied
        # first metric, allowing wbw to be tested as a second metric (the normal use case)
        self._base_metric_test({'firsts': [0, 0], 'wbw': {'wbw1': [2, 0]}})

    def test_npullups(self):
        self._base_metric_test({'npullups': [2, 0]})

    def test_pullup_debates(self):
        self._base_metric_test({'pullup_debates': [2, 2]})

    def test_pullup_debates_with_only_debate_flags(self):
        DebateTeam.objects.filter(team=self.team1).update(flags=[])
        self._base_metric_test({'npullups': [0, 0], 'pullup_debates': [2, 2]})

    def test_pullup_debates_with_only_team_flags(self):
        Debate.objects.filter(round__tournament=self.tournament).update(flags=[])
        self._base_metric_test({'npullups': [2, 0], 'pullup_debates': [2, 2]})

    def test_pullup_debates_with_multiple_pullups(self):
        Debate.objects.filter(round__tournament=self.tournament).update(flags=[])
        DebateTeam.objects.filter(team=self.team2, debate__round__seq=1).update(flags=['pullup'])
        DebateTeam.objects.filter(debate__round__seq=2, team=self.team1).update(flags=[])
        self._base_metric_test({'npullups': [1, 1], 'pullup_debates': [1, 1]})

    def test_pullup_debates_with_points(self):
        self._base_metric_test({'points': [2, 0], 'npullups': [2, 0], 'pullup_debates': [2, 2]})

    def test_num_debates(self):
        self._base_metric_test({'num_debates': [2, 2]})

    def test_num_debates_combinable(self):
        self._base_metric_test({'points': [2, 0], 'num_debates': [2, 2], 'speaks_sum': [203, 197]})

    def test_num_debates_up_to_round(self):
        generator = TeamStandingsGenerator(('num_debates',), ())
        rd = Round.objects.get(tournament=self.tournament, seq=1)
        with suppress_logs('standings.metrics', logging.INFO):
            standings = generator.generate(self.tournament.team_set.all(), round=rd)
        self.assertEqual(standings.get_standing(self.team1).metrics['num_debates'], 1)
        self.assertEqual(standings.get_standing(self.team2).metrics['num_debates'], 1)

    def test_num_debates_ignores_unconfirmed_ballot_submissions(self):
        # A superseded ballot submission must not count as another debate
        for debate in Debate.objects.filter(round__tournament=self.tournament):
            ballotsub = BallotSubmission.objects.create(debate=debate, confirmed=False, discarded=True)
            for dt in debate.debateteam_set.all():
                TeamScore.objects.create(debate_team=dt, ballot_submission=ballotsub,
                    margin=0, points=0, score=100, win=False, votes_given=0, votes_possible=1)
        self._base_metric_test({'num_debates': [2, 2]})

    def test_num_debates_excludes_byes(self):
        rd = Round.objects.create(tournament=self.tournament, seq=4, schedule_group=4)
        debate = Debate.objects.create(round=rd)
        dt = DebateTeam.objects.create(debate=debate, team=self.team1, side=DebateSide.BYE)
        ballotsub = BallotSubmission.objects.create(debate=debate, confirmed=True,
            submitter_type=BallotSubmission.Submitter.AUTOMATION)
        TeamScore.objects.create(debate_team=dt, ballot_submission=ballotsub, points=1, win=True)
        self._base_metric_test({'points': [3, 0], 'num_debates': [2, 2]})

    def test_num_debates_with_extra_team(self):
        team_extra = Team.objects.create(tournament=self.tournament, reference="extra", use_institution_prefix=False)
        generator = TeamStandingsGenerator(('num_debates',), ('rank',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(team_extra).metrics['num_debates'], 0)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, True))
        self.assertEqual(standings.get_standing(team_extra).rankings['rank'], (3, False))

    def test_points_ranked(self):
        generator = TeamStandingsGenerator(('points',), ('rank',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).metrics['points'], 2)
        self.assertEqual(standings.get_standing(self.team2).metrics['points'], 0)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, False))

    def test_speaks_ranked(self):
        generator = TeamStandingsGenerator(('speaks_sum',), ('rank',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).metrics['speaks_sum'], 203)
        self.assertEqual(standings.get_standing(self.team2).metrics['speaks_sum'], 197)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, False))

    def test_points_speaks_subrank(self):
        generator = TeamStandingsGenerator(('points', 'speaks_sum'), ('rank', 'subrank'))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).metrics['points'], 2)
        self.assertEqual(standings.get_standing(self.team2).metrics['points'], 0)
        self.assertEqual(standings.get_standing(self.team1).metrics['speaks_sum'], 203)
        self.assertEqual(standings.get_standing(self.team2).metrics['speaks_sum'], 197)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, False))
        self.assertEqual(standings.get_standing(self.team1).rankings['subrank'], (1, False))
        self.assertEqual(standings.get_standing(self.team2).rankings['subrank'], (1, False))

    def test_institution_rank_uses_full_precedence(self):
        # team1 has more points but team2 has higher speaks, so ranking within
        # the institution must not ignore the first metric
        institution = Institution.objects.create(name="Institution", code="Inst")
        self.tournament.team_set.update(institution=institution)
        TeamScore.objects.filter(debate_team__team=self.team2).update(score=110)

        # speaks_sum is computed in SQL, draw_strength is not; both paths must agree
        for metrics in [('points', 'speaks_sum'), ('points', 'draw_strength')]:
            with self.subTest(metrics=metrics):
                generator = TeamStandingsGenerator(metrics, ('rank', 'institution_rank'))
                standings = self.get_standings(generator)
                self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
                self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, False))
                self.assertEqual(standings.get_standing(self.team1).rankings['institution_rank'], (1, False))
                self.assertEqual(standings.get_standing(self.team2).rankings['institution_rank'], (2, False))

    def test_double_metric_error(self):
        self.assertRaises(StandingsError, TeamStandingsGenerator, ('points', 'wbw', 'points'), ('rank',))

    def test_points_with_extra_team(self):
        # check that a team with no debates doesn't throw off the rankings
        team_extra = Team.objects.create(tournament=self.tournament, reference="extra", use_institution_prefix=False)
        generator = TeamStandingsGenerator(('points',), ('rank',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, False))
        self.assertEqual(standings.get_standing(team_extra).rankings['rank'], (3, False))

    def test_draw_strength_rank_no_debates(self):
        team_extra = Team.objects.create(tournament=self.tournament, reference="extra", use_institution_prefix=False)
        generator = TeamStandingsGenerator(('points',), ('rank', 'subrank'), extra_metrics=('draw_strength_rank',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).metrics['draw_strength_rank'], 2)
        self.assertEqual(standings.get_standing(self.team2).metrics['draw_strength_rank'], 1)
        self.assertIsNone(standings.get_standing(team_extra).metrics['draw_strength_rank'])

    def test_wins_with_extra_team(self):
        # check that a team with no debates doesn't throw off the rankings
        team_extra = Team.objects.create(tournament=self.tournament, reference="extra", use_institution_prefix=False)
        generator = TeamStandingsGenerator(('wins',), ('rank',))
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
        self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, True))
        self.assertEqual(standings.get_standing(team_extra).rankings['rank'], (2, True))

    def test_metrics_with_different_joins(self):
        # Check that metrics that add a join do not interfere with other metrics
        self.set_up_speaker_scores(1)
        self.set_up_speaker_scores(2)
        self._base_metric_test({'wins': [2, 0], 'speaks_ind_avg': [101.5, 98.5]})

    def test_metric_query_groups_with_multiple_ballot_versions(self):
        self.set_up_speaker_scores(1)
        self.set_up_speaker_scores(2)
        round = self.tournament.round_set.get(seq=2)
        debate = self.tournament.round_set.get(seq=1).debate_set.get()
        ballot = BallotSubmission.objects.create(debate=debate, confirmed=False)
        for dt in debate.debateteam_set.all():
            TeamScore.objects.create(debate_team=dt, ballot_submission=ballot, points=3, score=500)
            speaker = Speaker.objects.filter(team=dt.team).first()
            SpeakerScore.objects.create(debate_team=dt, ballot_submission=ballot,
                speaker=speaker, position=1, score=500)

        groups = (('wins', 'points', 'speaks_avg'), ('speaks_ind_avg',), ('npullups', 'pullup_debates'))
        expected = {'wins': [2, 0], 'speaks_ind_avg': [101.5, 98.5], 'points': [2, 0],
                    'npullups': [2, 0], 'speaks_avg': [101.5, 98.5], 'pullup_debates': [2, 2]}
        for metrics in (tuple(expected), *groups):
            with self.subTest(metrics=metrics):
                extra_metrics = tuple(key for key in expected if key not in metrics)
                generator = TeamStandingsGenerator(metrics, ('rank',), extra_metrics)
                with CaptureQueriesContext(connection) as queries:
                    standings = generator.generate(self.tournament.team_set.all(), round=round)

                for key, values in expected.items():
                    for team, value in zip((self.team1, self.team2), values):
                        self.assertEqual(standings.get_standing(team).metrics[key], value)
                self.assertEqual(standings.get_standing(self.team1).rankings['rank'], (1, False))
                self.assertEqual(standings.get_standing(self.team2).rankings['rank'], (2, False))
                self.assertEqual(standings.metric_keys, list(metrics + extra_metrics))

                metric_queries = [q['sql'] for q in queries if any(f' AS "{group[0]}"' in q['sql'] for group in groups)]
                self.assertEqual(len(metric_queries), len(groups))
                for group in groups:
                    query, = [sql for sql in metric_queries if f' AS "{group[0]}"' in sql]
                    for key in group:
                        self.assertIn(f' AS "{key}"', query)
                    self.assertNotIn('DISTINCT', query)

    def test_metric_columns_follow_settings_order(self):
        # Query grouping must preserve the configured metric display order.
        self.set_up_speaker_scores(1)
        self.set_up_speaker_scores(2)
        generator = TeamStandingsGenerator(('wins', 'speaks_ind_avg', 'points'), ())
        standings = self.get_standings(generator)
        self.assertEqual(standings.metric_keys, ['wins', 'speaks_ind_avg', 'points'])


class IgnorableDebateMixin:

    def set_up_ignorable_debate(self):
        adj = Adjudicator.objects.get()
        rd = Round.objects.create(tournament=self.tournament, seq=3, schedule_group=3)
        debate = Debate.objects.create(round=rd)
        dt1 = DebateTeam.objects.create(debate=debate, team=self.team1, side=DebateSide.AFF)
        dt2 = DebateTeam.objects.create(debate=debate, team=self.team2, side=DebateSide.NEG)
        DebateAdjudicator.objects.create(debate=debate, adjudicator=adj, type=DebateAdjudicator.TYPE_CHAIR)
        ballotsub = BallotSubmission.objects.create(debate=debate, confirmed=True)
        TeamScore.objects.create(debate_team=dt1, ballot_submission=ballotsub,
            margin=-25, points=0, score=300, win=False, votes_given=0, votes_possible=3)
        TeamScore.objects.create(debate_team=dt2, ballot_submission=ballotsub,
            margin=+25, points=1, score=325, win=True,  votes_given=3, votes_possible=3)
        return debate

    def set_up_speaker_scores(self, position):
        super().set_up_speaker_scores(position)
        speaker1 = Speaker.objects.filter(team=self.team1, name="Speaker 1").first()
        speaker2 = Speaker.objects.filter(team=self.team2, name="Speaker 2").first()
        rd = Round.objects.get(tournament=self.tournament, seq=3, schedule_group=3)
        dt1 = DebateTeam.objects.get(debate__round=rd, team=self.team1)
        dt2 = DebateTeam.objects.get(debate__round=rd, team=self.team2)
        ballotsub = BallotSubmission.objects.get(debate__round=rd)
        SpeakerScore.objects.create(debate_team=dt1, ballot_submission=ballotsub,
            speaker=speaker1, position=position, score=350)
        SpeakerScore.objects.create(debate_team=dt2, ballot_submission=ballotsub,
            speaker=speaker2, position=position, score=375)


class TestStandingsWithEliminationRound(IgnorableDebateMixin, TestTrivialStandings):

    def setUp(self):
        super().setUp()
        debate = self.set_up_ignorable_debate()
        debate.round.stage = Round.Stage.ELIMINATION
        debate.round.save()


class TestStandingsWithUnconfirmedBallotSubmission(IgnorableDebateMixin, TestTrivialStandings):

    def setUp(self):
        super().setUp()
        debate = self.set_up_ignorable_debate()
        debate.ballotsubmission_set.update(confirmed=False)

    def test_draw_strength(self):
        # The ignorable debate still counts as an opponent (because they definitely faced each
        # other) but does not count as a win (because it's unconfirmed). So the losing team has
        # faced the winning team 3 times (including ignorable debate), and the winning team has 2
        # wins (excluding ignorable debate), for a losing team draw strength of 3 * 2 = 6.
        self._base_metric_test({'draw_strength': [0, 6]})

    def test_draw_strength_speaks(self):
        self._base_metric_test({'draw_strength_speaks': [591, 609]})


class TestBasicStandings(TestCase):

    TEAMS = "ABCD"

    testdata = dict()
    testdata[1] = \
        {'rankings': {('points', 'speaks_sum'): ['A', 'D', 'C', 'B'],
                      ('points', 'speaks_sum', 'draw_strength', 'margin_sum'): ['A', 'D', 'C', 'B']},
         'standings': {'A': {'against': {'B': 2, 'C': 0, 'D': 'n/a'},
                             'draw_strength': 2,
                             'margin_sum': 46.0,
                             'points': 2,
                             'speaks_sum': 804.5},
                       'B': {'against': {'A': 0, 'C': 'n/a', 'D': 0},
                             'draw_strength': 6,
                             'margin_sum': -62.0,
                             'points': 0,
                             'speaks_sum': 753.5},
                       'C': {'against': {'A': 1, 'B': 'n/a', 'D': 1},
                             'draw_strength': 6,
                             'margin_sum': 8.0,
                             'points': 2,
                             'speaks_sum': 784.5},
                       'D': {'against': {'A': 'n/a', 'B': 1, 'C': 1},
                             'draw_strength': 4,
                             'margin_sum': 8.0,
                             'points': 2,
                             'speaks_sum': 787.5}},
         'teams': ['A', 'B', 'C', 'D'],
         'teamscores': [{'AB': {'A': {'margin': 22.5,  'points': 1, 'score': 265.0, 'win': True,  'votes_given': 1, 'votes_possible': 1},
                                'B': {'margin': -22.5, 'points': 0, 'score': 242.5, 'win': False, 'votes_given': 0, 'votes_possible': 1}},
                         'CD': {'C': {'margin': 20.0,  'points': 1, 'score': 273.0, 'win': True,  'votes_given': 1, 'votes_possible': 1},
                                'D': {'margin': -20.0, 'points': 0, 'score': 253.0, 'win': False, 'votes_given': 0, 'votes_possible': 1}}},
                        {'AC': {'A': {'margin': -1.5,  'points': 0, 'score': 263.5, 'win': False, 'votes_given': 0, 'votes_possible': 1},
                                'C': {'margin': 1.5,   'points': 1, 'score': 265.0, 'win': True,  'votes_given': 1, 'votes_possible': 1}},
                         'BD': {'B': {'margin': -14.5, 'points': 0, 'score': 260.0, 'win': False, 'votes_given': 0, 'votes_possible': 1},
                                'D': {'margin': 14.5,  'points': 1, 'score': 274.5, 'win': True,  'votes_given': 1, 'votes_possible': 1}}},
                        {'AB': {'A': {'margin': 25.0,  'points': 1, 'score': 276.0, 'win': True,  'votes_given': 1, 'votes_possible': 1},
                                'B': {'margin': -25.0, 'points': 0, 'score': 251.0, 'win': False, 'votes_given': 0, 'votes_possible': 1}},
                         'CD': {'C': {'margin': -13.5, 'points': 0, 'score': 246.5, 'win': False, 'votes_given': 0, 'votes_possible': 1},
                                'D': {'margin': 13.5,  'points': 1, 'score': 260.0, 'win': True,  'votes_given': 1, 'votes_possible': 1}}}]}

    rankings = ('rank',)

    def setup_testdata(self, testdata):
        tournament = Tournament.objects.create(slug="basicstandingstest", name="Basic standings test")
        teams = dict()
        for team_name in testdata["teams"]:
            inst = Institution.objects.create(code=team_name, name=team_name)
            team = Team.objects.create(tournament=tournament, institution=inst, reference=team_name, use_institution_prefix=False)
            teams[team_name] = team
        inst = Institution.objects.create(code="Adjs", name="Adjudicators")
        for i in range(len(testdata["teams"])//2):
            Adjudicator.objects.create(tournament=tournament, institution=inst, name="Adjudicator {:d}".format(i), base_score=5)
            Venue.objects.create(name="Venue {:d}".format(i), priority=10)
        adjs = list(Adjudicator.objects.all())
        venues = list(Venue.objects.all())
        sides = [DebateSide.AFF, DebateSide.NEG]

        for r, debatedict in enumerate(testdata["teamscores"]):
            rd = Round.objects.create(tournament=tournament, seq=r, schedule_group=r, abbreviation="R{:d}".format(r))
            for adj, venue, (teamnames, teamscores) in zip(adjs, venues, debatedict.items()):
                debate = Debate.objects.create(round=rd, venue=venue)
                for team, side in zip(teamnames, sides):
                    DebateTeam.objects.create(debate=debate, team=teams[team], side=side)
                DebateAdjudicator.objects.create(debate=debate, adjudicator=adj, type=DebateAdjudicator.TYPE_CHAIR)
                ballotsub = BallotSubmission.objects.create(debate=debate, confirmed=True)
                for team, teamscore_dict in teamscores.items():
                    dt = DebateTeam.objects.get(debate=debate, team=teams[team])
                    TeamScore.objects.create(debate_team=dt, ballot_submission=ballotsub, **teamscore_dict)

        return tournament, teams

    def teardown_testdata(self, tournament):
        tournament.delete()

    def test_standings(self):
        for index, testdata in self.testdata.items():
            tournament, teams = self.setup_testdata(testdata)
            for metrics in testdata["rankings"].keys():
                with self.subTest(index=index, metrics=metrics):
                    generator = TeamStandingsGenerator(metrics, self.rankings)
                    with suppress_logs('standings.teams', logging.INFO), \
                            suppress_logs('standings.metrics', logging.INFO):
                        standings = generator.generate(tournament.team_set.all(), tournament=tournament)

                    self.assertEqual(len(standings), len(testdata["standings"]))
                    self.assertEqual(standings.metric_keys, list(metrics))

                    for teamname, expected in testdata["standings"].items():
                        team = teams[teamname]
                        standing = standings.get_standing(team)
                        for metric in metrics:
                            self.assertEqual(standing.metrics[metric], expected[metric])

                    ranked_teams = [teams[x] for x in testdata["rankings"][metrics]]
                    self.assertEqual(ranked_teams, standings.get_instance_list())

    # TODO check that WBW is correct when not in first metrics
    # TODO check that it doesn't break when not all metrics present
    # TODO check that it works for different rounds


class TestMissingStandings(TestCase):

    def setUp(self):
        self.tournament = Tournament.objects.create(slug="missingstandingstest", name="Missing standings test")
        self.team1 = Team.objects.create(tournament=self.tournament, reference="1", use_institution_prefix=False)
        self.team2 = Team.objects.create(tournament=self.tournament, reference="2", use_institution_prefix=False)

    def tearDown(self):
        self.tournament.delete()

    def get_standings(self, generator):
        with suppress_logs('standings.metrics', logging.INFO):
            return generator.generate(self.tournament.team_set.all(), tournament=self.tournament)

    def test_num_adjs_missing(self):
        generator = TeamStandingsGenerator(('num_adjs',), ())
        standings = self.get_standings(generator)
        self.assertEqual(standings.get_standing(self.team1).metrics['num_adjs'], 0)
        self.assertEqual(standings.get_standing(self.team2).metrics['num_adjs'], 0)


class TestTeamScoreFiltering(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(slug='team-score-filtering', name='Team score filtering')
        cls.active, cls.unconfirmed, cls.empty = [
            Team.objects.create(tournament=cls.tournament, reference=name)
            for name in ('Active', 'Unconfirmed', 'Empty')
        ]
        speaker = Speaker.objects.create(team=cls.active, name='Speaker')
        cls.rounds = []
        for seq in range(1, 5):
            rd = Round.objects.create(tournament=cls.tournament, seq=seq, schedule_group=seq,
                stage=Round.Stage.ELIMINATION if seq == 4 else Round.Stage.PRELIMINARY,
                weight=2 if seq == 1 else 1)
            cls.rounds.append(rd)
            debate = Debate.objects.create(round=rd, flags=['pullup'])
            dt = DebateTeam.objects.create(debate=debate, team=cls.active, side=DebateSide.AFF, flags=['pullup'])
            ballot = BallotSubmission.objects.create(debate=debate, confirmed=seq != 2)
            TeamScore.objects.create(debate_team=dt, ballot_submission=ballot,
                points=1, win=True, score=150, margin=4, votes_given=1, votes_possible=1, has_ghost=True)
            for position, score, ghost in ((1, 75, False), (2, 200, True), (cls.tournament.reply_position, 50, False)):
                SpeakerScore.objects.create(debate_team=dt, ballot_submission=ballot,
                    speaker=speaker, position=position, score=score, ghost=ghost)
            if seq == 2:
                other = DebateTeam.objects.create(debate=debate, team=cls.unconfirmed,
                    side=DebateSide.NEG, flags=['pullup'])
                TeamScore.objects.create(debate_team=other, ballot_submission=ballot, points=3, score=999)
            if seq == 1:
                draft = BallotSubmission.objects.create(debate=debate, confirmed=False)
                TeamScore.objects.create(debate_team=dt, ballot_submission=draft, points=3, score=999)
                SpeakerScore.objects.create(debate_team=dt, ballot_submission=draft,
                    speaker=speaker, position=1, score=999)

    def test_score_groups_preserve_pullups_and_teams_without_results(self):
        expected = {
            'points': 2, 'wins': 1, 'speaks_sum': 150, 'speaks_avg': 150, 'speaks_stddev': 0,
            'margin_sum': 4, 'margin_avg': 4, 'num_adjs': 3, 'num_iron': 1,
            'speaks_ind_avg': 75, 'npullups': 2, 'pullup_debates': 2,
        }
        for precedence in (('points',), ('speaks_ind_avg',), ('npullups',), ('points', 'speaks_ind_avg')):
            with self.subTest(precedence=precedence):
                extras = tuple(key for key in expected if key not in precedence)
                generator = TeamStandingsGenerator(precedence, ('rank',), extras)
                standings = generator.generate(self.tournament.team_set.all(), round=self.rounds[1])
                self.assertEqual(standings.get_standing(self.active).metrics, expected)
                self.assertEqual(set(standings.infos), {self.active, self.unconfirmed, self.empty})
                for team in (self.unconfirmed, self.empty):
                    metrics = standings.get_standing(team).metrics
                    self.assertEqual(metrics['wins'], 0)
                    self.assertIsNone(metrics['points'])
                    self.assertIsNone(metrics['speaks_avg'])
                    self.assertIsNone(metrics['speaks_ind_avg'])
                    self.assertEqual(metrics['npullups'], int(team == self.unconfirmed))
                self.assertEqual(standings.get_standing(self.active).rankings['rank'], (1, False))

    def test_without_round_or_explicit_tournament(self):
        generator = TeamStandingsGenerator(('points',), ('rank',), ('speaks_ind_avg', 'npullups'))
        standings = generator.generate(self.tournament.team_set.all())
        self.assertEqual(standings.get_standing(self.active).metrics,
                         {'points': 3, 'speaks_ind_avg': 75, 'npullups': 3})

    def test_empty_selection(self):
        generator = TeamStandingsGenerator(('points',), ('rank',), ('speaks_ind_avg', 'npullups'))
        self.assertEqual(len(generator.generate(self.tournament.team_set.none())), 0)

    def test_ballot_scope_includes_every_selected_tournament(self):
        tournament = Tournament.objects.create(slug='other-score-filtering', name='Other score filtering')
        team = Team.objects.create(tournament=tournament, reference='Other')
        rd = Round.objects.create(tournament=tournament, seq=1, schedule_group=1)
        debate = Debate.objects.create(round=rd)
        dt = DebateTeam.objects.create(debate=debate, team=team, side=DebateSide.AFF)
        ballot = BallotSubmission.objects.create(debate=debate, confirmed=True)
        TeamScore.objects.create(debate_team=dt, ballot_submission=ballot, points=3)

        generator = TeamStandingsGenerator(('points',), ('rank',))
        standings = generator.generate(Team.objects.filter(pk__in=[self.active.pk, team.pk]))
        for participant in (self.active, team):
            standing = standings.get_standing(participant)
            self.assertEqual(standing.metrics['points'], 3)
            self.assertEqual(standing.rankings['rank'], (1, True))
