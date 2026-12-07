import json

from participants.models import Coach, Institution, Speaker, Team, TournamentInstitution
from registration.views import BaseCreateTeamFormView
from utils.misc import reverse_tournament
from utils.tests import BaseMinimalTournamentTestCase


class InstitutionalLandingPageTests(BaseMinimalTournamentTestCase):

    def test_teams_table_sorts_by_team_column(self):
        self.tournament.round_set.create(seq=1, name='Round 1', abbreviation='R1')
        tournament_institution = TournamentInstitution.objects.create(
            tournament=self.tournament, institution=Institution.objects.first(),
        )
        coach = Coach.objects.create(tournament_institution=tournament_institution, name='Coach', url_key='test-coach')
        url = reverse_tournament('reg-inst-landing', self.tournament, kwargs={'url_key': coach.url_key})

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        _, teams_table = json.loads(response.context['tables_data'])
        self.assertEqual(teams_table['sort_history'], [{'key': 'team', 'order': 'asc'}])
        self.assertIn('team', [column['key'] for column in teams_table['head']])


class TestNumericalReference(BaseMinimalTournamentTestCase):

    def setUp(self):
        super().setUp()
        self.team = Team(tournament=self.tournament, institution=Institution.objects.first())

    def test_first_numerical_reference_starts_at_one(self):
        reference = BaseCreateTeamFormView._numerical_reference(self.team, [])

        self.assertEqual(reference, '1')

    def test_numerical_reference_increments_highest_number(self):
        for reference in ('2', '10'):
            Team.objects.create(tournament=self.tournament, institution=self.team.institution, reference=reference)

        reference = BaseCreateTeamFormView._numerical_reference(self.team, [])

        self.assertEqual(reference, '11')


class TestInitialsReference(BaseMinimalTournamentTestCase):

    def setUp(self):
        super().setUp()
        self.institution = Institution.objects.first()
        self.team = Team.objects.create(
            tournament=self.tournament,
            institution=self.institution,
            reference='',
        )

    def test_null_last_name_does_not_raise(self):
        speakers = [
            Speaker(name='Alice', last_name='Smith'),
            Speaker(name='Bob', last_name=None),
        ]
        reference = BaseCreateTeamFormView._initials_reference(self.team, speakers, exclude_team=self.team)
        self.assertEqual(reference, 'S')

    def test_empty_last_name_does_not_raise(self):
        speakers = [Speaker(name='Alice', last_name='')]
        reference = BaseCreateTeamFormView._initials_reference(self.team, speakers, exclude_team=self.team)
        self.assertEqual(reference, '')

    def test_partial_team_uses_only_registered_speakers(self):
        speakers = [Speaker(name='Alice', last_name='Smith')]
        reference = BaseCreateTeamFormView._initials_reference(self.team, speakers, exclude_team=self.team)
        self.assertEqual(reference, 'S')
