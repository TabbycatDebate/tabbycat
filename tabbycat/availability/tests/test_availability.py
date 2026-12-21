from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError

from availability.views import UpdateAdjudicatorsAvailabilityView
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

    def test_failed_log_rolls_back_availability(self):
        set_availability(Adjudicator.objects.all(), self.round)
        self.client.force_login(get_user_model().objects.create_superuser(username='admin'))
        url = reverse_round('availability-update-adjudicators', self.round)

        for error in (IntegrityError, RuntimeError):
            with (
                self.subTest(error=error),
                patch.object(UpdateAdjudicatorsAvailabilityView, 'log_action', side_effect=error) as log,
                self.assertLogs('django.request', level='ERROR'),
                patch('availability.views.logger.exception'),
            ):
                response = self.client.post(url, {}, content_type='application/json')
                log.assert_called_once()
                self.assertEqual(response.status_code, 500)
                self.assertEqual(self.round.active_adjudicators.count(), 8)
