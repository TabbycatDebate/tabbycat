from django.test import TestCase

from adjallocation.models import DebateAdjudicator
from draw.manager import DrawManager
from draw.models import Debate
from participants.models import Adjudicator, Team
from tournaments.models import Round, Tournament

from ..archive import Exporter


class TestExporter(TestCase):

    def setUp(self):
        self.tournament = Tournament.objects.create(slug='export', name='Export')
        self.round = Round.objects.create(tournament=self.tournament, seq=1, draw_type=Round.DrawType.RANDOM)

    def test_bye_debates(self):
        for result in ['points', 'none']:
            with self.subTest(bye_team_results=result):
                self.tournament.preferences['draw_rules__bye_team_results'] = result
                team = Team.objects.create(tournament=self.tournament, reference=result)
                DrawManager(self.round)._make_bye_debates([team], 0)

                round_tag = Exporter(self.tournament).create_all().find('round')

                self.assertIn('T%d' % team.id, [bye.text for bye in round_tag.findall('bye')])
                self.assertEqual(round_tag.findall('debate'), [])

    def test_panel_without_chair(self):
        adj = Adjudicator.objects.create(tournament=self.tournament, name='Panellist', base_score=5)
        debate = Debate.objects.create(round=self.round)
        DebateAdjudicator.objects.create(debate=debate, adjudicator=adj, type=DebateAdjudicator.TYPE_PANEL)

        debate_tag = Exporter(self.tournament).create_all().find('round/debate')

        self.assertEqual(debate_tag.get('adjudicators'), 'A%d' % adj.id)
        self.assertIsNone(debate_tag.get('chair'))
