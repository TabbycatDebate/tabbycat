from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import Client, override_settings, TestCase

from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from motions.models import Motion, RoundMotion
from participants.models import Team
from tournaments.models import Round, Tournament
from utils.misc import reverse_round, reverse_tournament
from venues.models import Venue


@override_settings(ENABLE_PUSH_NOTIFICATIONS=False)
class PublicationCacheTest(TestCase):

    def setUp(self):
        cache_dir = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(CACHES={
            'default': {
                'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
                'LOCATION': cache_dir,
            },
        }))
        self.tournament = Tournament.objects.create(name='Publication test', slug='publication-test')
        self.round = Round.objects.create(
            tournament=self.tournament, seq=1, name='Round 1', abbreviation='R1',
            draw_type=Round.DrawType.RANDOM, draw_status=Round.Status.CONFIRMED,
        )
        self.client.force_login(get_user_model().objects.create_user('publisher', is_superuser=True))
        self.public = Client()

    def publish(self, view_name):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse_round(view_name, self.round))
        self.assertEqual(response.status_code, 302)

    def assert_cached(self, url, response):
        cached = self.public.get(url)
        self.assertIsNone(cached.context)
        self.assertEqual(cached.content, response.content)

    def test_public_draw_refreshes_on_each_release_transition(self):
        room = Venue.objects.create(tournament=self.tournament, name='Publication room', priority=1)
        debate = Debate.objects.create(round=self.round, venue=room)
        for side in (DebateSide.AFF, DebateSide.NEG):
            team = Team.objects.create(tournament=self.tournament, reference=f'Team {side.value + 1}')
            DebateTeam.objects.create(debate=debate, team=team, side=side)

        home_url = reverse_tournament('tournament-public-index', self.tournament)
        for mode, url in (
            ('current', reverse_tournament('draw-public-current-rounds', self.tournament)),
            ('all-released', reverse_round('draw-public-for-round', self.round)),
        ):
            with self.subTest(mode=mode):
                self.tournament.preferences['public_features__public_draw'] = mode
                response = self.public.get(url)
                self.assertTemplateUsed(response, 'draw_not_released.html')
                self.assert_cached(url, response)
                if mode == 'current':
                    home = self.public.get(home_url)
                    self.assertFalse(home.context['tournament'].public_draws_available)
                    self.assert_cached(home_url, home)

                for action in ('draw-teams-release', 'draw-release', 'draw-unrelease', 'draw-release'):
                    self.publish(action)
                    template = 'draw_not_released.html' if action == 'draw-unrelease' else 'draw_display_by.html'
                    response = self.public.get(url)
                    self.assertTemplateUsed(response, template)
                    if action == 'draw-unrelease':
                        self.assertNotContains(response, room.name)
                    else:
                        self.assertContains(response, room.name)
                    self.assert_cached(url, response)
                    if mode == 'current':
                        home = self.public.get(home_url)
                        self.assertEqual(home.context['tournament'].public_draws_available, action != 'draw-unrelease')
                        self.assert_cached(home_url, home)
                self.publish('draw-unrelease')

    def test_public_motions_refresh_on_release_and_unrelease(self):
        self.tournament.preferences['public_features__public_motions'] = True
        motion = Motion.objects.create(tournament=self.tournament, text='Publication cache test motion')
        RoundMotion.objects.create(round=self.round, motion=motion)
        url = reverse_tournament('motions-public', self.tournament)

        response = self.public.get(url)
        self.assertNotContains(response, motion.text)
        self.assert_cached(url, response)

        self.publish('motions-release')
        response = self.public.get(url)
        self.assertContains(response, motion.text)
        self.assert_cached(url, response)

        self.publish('motions-unrelease')
        response = self.public.get(url)
        self.assertNotContains(response, motion.text)
        self.assert_cached(url, response)
