from participants.models import Institution, Speaker, Team
from registration.views import BaseCreateTeamFormView
from utils.tests import BaseMinimalTournamentTestCase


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
