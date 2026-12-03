import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connections
from django.test import Client, override_settings, TransactionTestCase
from django.utils.cache import get_cache_key
from django.utils.translation import get_language

from draw.cache import draw_page_token_key, draw_table_key
from draw.tables import build_public_draw_table
from draw.views import PublicDrawForCurrentRoundsView
from tournaments.models import Round
from utils.misc import reverse_round, reverse_tournament
from utils.tests import CompletedTournamentTestMixin, TableViewTestsMixin


REDIS_URL = os.environ.get('TABBYCAT_TEST_REDIS_URL')


@skipUnless(REDIS_URL, 'Set TABBYCAT_TEST_REDIS_URL to run Redis integration tests')
@override_settings(ENABLE_PUSH_NOTIFICATIONS=False, LANGUAGES=[('en', 'English'), ('fr', 'French')])
class PublicDrawCacheTests(CompletedTournamentTestMixin, TableViewTestsMixin, TransactionTestCase):
    round_seq = 3

    def setUp(self):
        self.enterContext(override_settings(CACHES={
            'default': {
                'BACKEND': 'django_redis.cache.RedisCache',
                'LOCATION': REDIS_URL,
                'KEY_PREFIX': f'test-public-draw:{uuid4().hex}',
            },
        }))
        self.addCleanup(cache.delete_pattern, '*')
        super().setUp()
        self.tournament.round_set.filter(seq__lt=self.round.seq).update(completed=True)
        self.tournament.round_set.filter(seq__gte=self.round.seq).update(completed=False)
        self.round.draw_status = Round.Status.CONFIRMED
        self.round.save(update_fields=['draw_status'])
        self.admin = Client()
        self.admin.force_login(get_user_model().objects.create_superuser('tab-director'))
        self.client.cookies[settings.CSRF_COOKIE_NAME] = 'a' * 32

    def change_draw_status(self, view_name):
        response = self.admin.post(reverse_round(view_name, self.round))
        self.assertRedirects(response, reverse_round('draw-display', self.round),
            fetch_redirect_response=False)
        self.round.refresh_from_db()

    def test_release_publishes_tables_before_a_burst_of_public_requests(self):
        self.tournament.preferences['public_features__public_draw'] = 'current'
        url = reverse_tournament('draw-public-current-rounds', self.tournament)
        self.assertContains(self.client.get(url), 'has yet to be released')
        readers = 8
        start = Barrier(readers, timeout=10)
        languages = ['en', 'fr'] * (readers // 2)
        built_languages = []

        def build_table(round, debates):
            built_languages.append(get_language())
            return build_public_draw_table(round, debates)

        def get_draw(language):
            try:
                start.wait()
                client = Client()
                client.cookies[settings.CSRF_COOKIE_NAME] = self.client.cookies[settings.CSRF_COOKIE_NAME].value
                response = client.get(url, headers={'Accept-Language': language})
                payload = response.content.decode().split('tablesData:', 1)[1].lstrip()
                return response.status_code, json.JSONDecoder().raw_decode(payload)[0]
            finally:
                connections.close_all()

        with (
            patch('draw.cache.build_public_draw_table', side_effect=build_table) as build,
            patch('draw.views.build_public_draw_table', side_effect=AssertionError('Public request rebuilt the table')),
        ):
            self.change_draw_status('draw-release')
            self.assertEqual(build.call_count, 2)
            snapshots = {
                language: json.loads(cache.get(draw_table_key(self.round.pk, language))[1])
                for language in set(languages)
            }
            with ThreadPoolExecutor(max_workers=readers) as pool:
                responses = list(pool.map(get_draw, languages))
            self.assertEqual(build.call_count, 2)

        self.assertEqual(responses, [(200, [snapshots[language]]) for language in languages])
        self.assertEqual(len(snapshots['en']['data']), self.round.debate_set.count())
        self.assertCountEqual(built_languages, ('en', 'fr'))

    def test_unrelease_rotates_cached_pages_and_rerelease_publishes_a_fresh_table(self):
        token_key = draw_page_token_key(self.tournament.slug)
        for mode, url in (
            ('current', reverse_tournament('draw-public-current-rounds', self.tournament)),
            ('all-released', reverse_round('draw-public-for-round', self.round)),
        ):
            with self.subTest(mode=mode):
                self.tournament.preferences['public_features__public_draw'] = mode
                self.change_draw_status('draw-release')
                released = self.client.get(url)
                self.assertResponseTableRowCountsEqual(released, [self.round.debate_set.count()])
                self.assertIn('no-store', released.headers['Cache-Control'])
                token = cache.get(token_key)
                state = released.context['view'].get_draw_page_cache_state()
                prefix = f'{self.tournament.slug}:{token}:{state}'
                french = self.client.get(url, headers={'Accept-Language': 'fr'})
                old_keys = [get_cache_key(page.wsgi_request, key_prefix=prefix) for page in (released, french)]
                self.assertTrue(all(old_keys))
                self.assertNotEqual(*old_keys)
                self.assertEqual(self.client.get(url).content, released.content)
                self.assertIsNone(self.client.get(url).context)

                with patch('draw.cache.build_public_draw_table') as build:
                    self.change_draw_status('draw-unrelease')
                    build.assert_not_called()
                hidden = self.client.get(url)
                self.assertContains(hidden, 'has yet to be released')
                self.assertNoTables(hidden)
                self.assertNoTables(self.client.get(url, headers={'Accept-Language': 'fr'}))
                self.assertNotEqual(cache.get(token_key), token)
                self.assertTrue(all(cache.get(key) for key in old_keys))
                self.assertIsNone(cache.get(draw_table_key(self.round.pk, 'en')))

                self.change_draw_status('draw-teams-release')
                teams_only = self.get_table_data(self.client.get(url))
                self.assertEqual(len(teams_only[0]['data']), self.round.debate_set.count())
                self.assertNotEqual(teams_only[0]['head'], self.get_table_data(released)[0]['head'])
                self.change_draw_status('draw-release')
                self.assertEqual(self.get_table_data(self.client.get(url)), self.get_table_data(released))
                self.change_draw_status('draw-unrelease')

    def test_tournament_home_expires_with_the_draw_pages(self):
        self.tournament.preferences['public_features__public_draw'] = 'current'
        url = reverse_tournament('tournament-public-index', self.tournament)
        for view in ('draw-release', 'draw-unrelease'):
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertIsNone(self.client.get(url).context)
            self.change_draw_status(view)
            self.assertIsNotNone(self.client.get(url).context)

    def test_public_page_can_render_a_missing_snapshot_without_refilling_it(self):
        self.tournament.preferences['public_features__public_draw'] = 'current'
        self.change_draw_status('draw-release')
        key = draw_table_key(self.round.pk, 'en')
        self.assertTrue(cache.delete(key))
        url = reverse_tournament('draw-public-current-rounds', self.tournament)
        self.assertResponseTableRowCountsEqual(self.client.get(url), [self.round.debate_set.count()])
        self.assertIsNone(cache.get(key))
        with patch.object(PublicDrawForCurrentRoundsView, 'get_context_data') as render:
            self.assertEqual(self.client.get(url).status_code, 200)
            render.assert_not_called()

    def test_api_draw_status_changes_use_the_same_publication(self):
        self.tournament.preferences['public_features__public_draw'] = 'all-released'
        api_url = reverse_round('api-round-detail', self.round)
        page_url = reverse_round('draw-public-for-round', self.round)
        token_key = draw_page_token_key(self.tournament.slug)
        snapshot_key = draw_table_key(self.round.pk, 'en')

        self.assertNoTables(self.client.get(page_url))
        start_token = cache.get(token_key)
        for status in (Round.Status.RELEASED, Round.Status.CONFIRMED):
            response = self.admin.patch(api_url, {'draw_status': status}, content_type='application/json')
            self.assertEqual(response.status_code, 200, response.data)
            token = cache.get(token_key)
            self.assertNotEqual(token, start_token)
            start_token = token
            if status == Round.Status.RELEASED:
                self.assertIsNotNone(cache.get(snapshot_key))
                self.assertResponseTableRowCountsEqual(self.client.get(page_url), [self.round.debate_set.count()])
            else:
                self.assertIsNone(cache.get(snapshot_key))
                self.assertNoTables(self.client.get(page_url))

    def test_unrelease_replaces_one_table_when_another_current_draw_is_still_public(self):
        self.tournament.preferences['public_features__public_draw'] = 'current'
        other_round = self.tournament.round_set.get(seq=4)
        other_round.schedule_group = self.round.schedule_group
        other_round.draw_status = Round.Status.RELEASED
        other_round.save(update_fields=['schedule_group', 'draw_status'])
        url = reverse_tournament('draw-public-current-rounds', self.tournament)

        self.change_draw_status('draw-release')
        released = self.client.get(url)
        self.assertResponseTableRowCountsEqual(released, [
            self.round.debate_set.count(), other_round.debate_set.count(),
        ])

        self.change_draw_status('draw-unrelease')
        hidden = self.get_table_data(self.client.get(url))
        self.assertEqual(hidden[0]['data'], [])
        self.assertEqual(hidden[1], self.get_table_data(released)[1])
