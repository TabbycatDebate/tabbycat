from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, override_settings, TestCase

from motions.models import Motion, RoundMotion
from tournaments.cache import public_page_token_key
from tournaments.models import Round
from utils.misc import reverse_round, reverse_tournament
from utils.tests import CompletedTournamentTestMixin, ConditionalTournamentViewSimpleLoadTestMixin


class PublicMotionStatisticsViewTest(ConditionalTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'motions-public-statistics'
    view_toggle_preference = 'tab_release__motion_tab_released'


@override_settings(ENABLE_PUSH_NOTIFICATIONS=False, PUBLIC_FAST_CACHE_TIMEOUT=60,
    LANGUAGES=[('en', 'English'), ('fr', 'French')])
class PublicMotionsCacheTest(CompletedTournamentTestMixin, TestCase):
    round_seq = 1

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.tournament.preferences['public_features__public_motions'] = True
        self.round.motions_status = Round.MotionsStatus.NOT_RELEASED
        self.round.save(update_fields=['motions_status'])
        self.motion = Motion.objects.create(tournament=self.tournament, text="This House would test motion releases.")
        RoundMotion.objects.create(round=self.round, motion=self.motion, seq=10)
        self.url = reverse_tournament('motions-public', self.tournament)
        self.client.cookies[settings.CSRF_COOKIE_NAME] = 'a' * 32
        self.admin = Client()
        self.admin.force_login(get_user_model().objects.create_superuser('motion-releaser'))

    def assert_cached_motion_visibility(self, visible):
        for language in ('en', 'fr'):
            with self.subTest(language=language):
                headers = {'Accept-Language': language}
                response = self.client.get(self.url, headers=headers)
                assertion = self.assertContains if visible else self.assertNotContains
                assertion(response, self.motion.text)
                cached = self.client.get(self.url, headers=headers)
                self.assertIsNone(cached.context)
                self.assertEqual(cached.content, response.content)

    def test_release_and_unrelease_invalidate_cached_languages(self):
        draw_key = public_page_token_key(self.tournament.slug, 'draw')
        cache.set(draw_key, 'draw-token')
        self.assert_cached_motion_visibility(False)

        for action, visible in (('motions-release', True), ('motions-unrelease', False)):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.admin.post(reverse_round(action, self.round))
            self.assertRedirects(response, reverse_round('draw-display', self.round), fetch_redirect_response=False)
            self.assert_cached_motion_visibility(visible)
            self.assertEqual(cache.get(draw_key), 'draw-token')

    def test_api_release_status_invalidates_cached_languages(self):
        url = reverse_round('api-round-detail', self.round)
        self.assert_cached_motion_visibility(False)

        for status, visible in (
            (Round.MotionsStatus.MOTIONS_RELEASED, True),
            (Round.MotionsStatus.NOT_RELEASED, False),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.admin.patch(url, {'motions_status': status}, content_type='application/json')
            self.assertEqual(response.status_code, 200, response.data)
            self.assert_cached_motion_visibility(visible)
