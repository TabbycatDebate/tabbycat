from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from adjallocation.models import DebateAdjudicator
from draw.models import Debate, DebateTeam
from participants.models import Adjudicator, Team
from results.models import BallotSubmission, TeamScore
from results.views import PublicResultsForRoundView
from tournaments.models import Round, Tournament


class PublicResultsTableTests(TestCase):

    def setUp(self):
        self.tournament = Tournament.objects.create(slug='public-results')
        self.round = Round.objects.create(tournament=self.tournament, seq=1, completed=True)

    def add_debate(self, points):
        debate = Debate.objects.create(round=self.round)
        ballot = BallotSubmission.objects.create(debate=debate, confirmed=True)
        for side, score in enumerate(points):
            team = Team.objects.create(tournament=self.tournament, reference=f'{debate.pk}-{side}')
            debate_team = DebateTeam.objects.create(debate=debate, team=team, side=side)
            TeamScore.objects.create(ballot_submission=ballot, debate_team=debate_team, win=score == max(points), points=score)
        adjudicator = Adjudicator.objects.create(tournament=self.tournament, name=f'Chair {debate.pk}')
        DebateAdjudicator.objects.create(debate=debate, adjudicator=adjudicator, type=DebateAdjudicator.TYPE_CHAIR)

    def make_view(self):
        view = PublicResultsForRoundView()
        request = RequestFactory().get('/')
        request.user = AnonymousUser()
        view.setup(request, tournament_slug=self.tournament.slug, round_seq=self.round.seq)
        view._tournament_from_url = self.tournament
        view.round = self.round
        return view

    def count_queries(self, table_method):
        getattr(self.make_view(), table_method)()  # Warm tournament preferences.
        with CaptureQueriesContext(connection) as queries:
            getattr(self.make_view(), table_method)()
        return len(queries)

    def test_queries_do_not_scale_with_debates(self):
        self.tournament.preferences['motions__show_motions_in_results'] = True
        self.tournament.preferences['motions__enable_motions'] = False
        self.tournament.preferences['debate_rules__teams_in_debate'] = 2
        methods = ('get_table_by_team', 'get_table_by_debate')
        for ballot_mode in ('per-adj', 'per-debate'):
            self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = ballot_mode
            self.round.debate_set.all().delete()
            self.add_debate((1, 0))
            one_debate = {method: self.count_queries(method) for method in methods}
            self.add_debate((0, 1))
            for method in methods:
                with self.subTest(ballot_mode=ballot_mode, table_method=method):
                    self.assertEqual(self.count_queries(method), one_debate[method])

    def test_bp_team_view_shows_all_placements_and_repeats_adjudicators(self):
        self.tournament.preferences['debate_rules__teams_in_debate'] = 4
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-debate'
        self.add_debate((2, 1, 0, 3))

        table = self.make_view().get_table_by_team().jsondict()
        keys = [header['key'] for header in table['head']]
        result_index = keys.index('result')
        adj_index = keys.index('adjudicators')
        self.assertEqual(len(table['data']), 4)
        for row in table['data']:
            popover = row[result_index]['popover']['content'][0]['text']
            for place in ('1st', '2nd', '3rd', '4th'):
                self.assertIn(f'({place})', popover)
            self.assertEqual(row[adj_index], table['data'][0][adj_index])
        self.assertIn('Chair', table['data'][0][adj_index]['text'])
