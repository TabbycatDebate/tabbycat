from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from participants.models import Speaker
from tournaments.models import Tournament
from utils.misc import reverse_tournament
from utils.tests import ConditionalTableViewTestsMixin


class PublicParticipantsViewTestCase(ConditionalTableViewTestsMixin, TestCase):

    view_toggle_preference = 'public_features__public_participants'
    view_name = 'participants-public-list'

    def expected_row_counts(self):
        return [
            self.tournament.adjudicator_set.count(),
            Speaker.objects.filter(team__tournament=self.tournament).count(),
        ]


class SpeakerEligibilityUpdateTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        tournament = Tournament.objects.create(slug='eligibility')
        tournament.current_round = tournament.round_set.create(seq=1)
        tournament.save()
        other_tournament = Tournament.objects.create(slug='other-eligibility')
        team = tournament.team_set.create(reference='First team')
        other_team = other_tournament.team_set.create(reference='Second team')
        cls.speaker = team.speaker_set.create(name='Local speaker')
        cls.second_speaker = team.speaker_set.create(name='Second local speaker')
        cls.other_speaker = other_team.speaker_set.create(name='Other speaker')
        cls.category = tournament.speakercategory_set.create(name='Novice', slug='novice', seq=1)
        cls.other_category = other_tournament.speakercategory_set.create(name='Novice', slug='novice', seq=1)
        cls.url = reverse_tournament('participants-speaker-update-eligibility', tournament)
        cls.admin = get_user_model().objects.create(username='eligibility-admin', is_superuser=True)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_rejects_malformed_batch_before_saving(self):
        response = self.client.post(self.url, {
            self.speaker.pk: {'type': self.category.pk, 'checked': True},
            self.second_speaker.pk: {'type': self.category.pk},
        }, content_type='application/json')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.speaker.categories.exists())

    def test_rejects_cross_tournament_batch_before_saving(self):
        for speaker, category in ((self.other_speaker, self.category), (self.second_speaker, self.other_category)):
            with self.subTest(speaker=speaker, category=category):
                response = self.client.post(self.url, {
                    self.speaker.pk: {'type': self.category.pk, 'checked': True},
                    speaker.pk: {'type': category.pk, 'checked': True},
                }, content_type='application/json')

                self.assertEqual(response.status_code, 400)
                self.assertFalse(self.speaker.categories.exists())
                self.assertFalse(speaker.categories.exists())

    def test_failed_log_rolls_back_membership(self):
        with (
            patch('participants.views.UpdateEligibilityEditView.log_action', side_effect=RuntimeError) as log,
            self.assertLogs('django.request', level='ERROR'),
            self.assertLogs('participants.views', level='ERROR'),
        ):
            response = self.client.post(self.url, {
                self.speaker.pk: {'type': self.category.pk, 'checked': True},
            }, content_type='application/json')

        log.assert_called_once()
        self.assertEqual(response.status_code, 500)
        self.assertFalse(self.speaker.categories.exists())

    def test_saves_and_removes_membership_within_tournament(self):
        for checked in (True, False):
            with self.subTest(checked=checked):
                response = self.client.post(self.url, {
                    self.speaker.pk: {'type': self.category.pk, 'checked': checked},
                }, content_type='application/json')

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.speaker.categories.filter(pk=self.category.pk).exists(), checked)
