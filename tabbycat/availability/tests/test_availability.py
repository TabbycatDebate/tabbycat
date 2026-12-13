import json

from django.contrib.auth import get_user_model

from checkins.models import Event, PersonIdentifier
from participants.models import Adjudicator, Institution
from tournaments.models import Round
from utils.misc import reverse_round
from utils.tests import BaseMinimalTournamentTestCase

from ..utils import activate_all, set_availability


class TestAvailability(BaseMinimalTournamentTestCase):

    def setUp(self):
        super().setUp()
        self.round = Round.objects.create(tournament=self.tournament, seq=1, schedule_group=1)

    def tearDown(self):
        super().tearDown()
        self.round.delete()

    def test_all_active(self):
        set_availability(Adjudicator.objects.all(), self.round)
        self.assertEqual(8, Adjudicator.objects.count())
        self.assertEqual(8, self.round.active_adjudicators.count())

    def test_one_disabled(self):
        set_availability(Adjudicator.objects.exclude(name="Adjudicator00"), self.round)
        self.assertEqual(8, Adjudicator.objects.count())
        self.assertEqual(7, self.round.active_adjudicators.count())

    def test_activate_all(self):
        Adjudicator.objects.create(institution=Institution.objects.get(code="INS0"), name="Unattached")
        activate_all(self.round)
        self.assertEqual(8, self.round.active_adjudicators.count())
        self.assertEqual(12, self.round.active_teams.count())
        self.assertEqual(8, self.round.active_venues.count())

    def test_team_availability_renders_checkin_members(self):
        self.client.force_login(get_user_model().objects.create_superuser(username='organizer'))
        team = self.tournament.team_set.first()
        speaker = team.speaker_set.first()
        identifier = PersonIdentifier.objects.create(person=speaker)
        Event.objects.create(tournament=self.tournament, identifier=identifier)

        response = self.client.get(reverse_round('availability-teams', self.round))
        self.assertContains(response, '<availability-table-container')
        data_script = '<script id="availability-tables-data" type="application/json">'
        self.assertContains(response, data_script)
        payload = response.content.decode().split(data_script, 1)[1].split('</script>', 1)[0]
        table, = json.loads(payload)
        column = next(i for i, header in enumerate(table['head']) if header['key'] == 'checked-in')
        row = next(row for row in table['data'] if row[0]['id'] == team.pk)
        member = next(member for member in row[column]['members'] if member['identifier'] == identifier.barcode)
        self.assertEqual(member['speaker'], speaker.name)
        self.assertTrue(member['time'])
