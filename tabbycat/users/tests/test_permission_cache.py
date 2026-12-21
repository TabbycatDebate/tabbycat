from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase

from tournaments.models import Tournament
from users.models import UserPermission
from users.permissions import has_permission, PERM_CACHE_KEY, Permission


class PermissionCacheTests(TestCase):

    def test_rolled_back_grant_is_never_published(self):
        user = get_user_model().objects.create_user(username='temporary')
        tournament = Tournament.objects.create(slug='temporary-grant')
        permission = Permission.VIEW_TEAMS
        key = PERM_CACHE_KEY % (user.pk, tournament.slug, permission)
        self.addCleanup(cache.delete, key)
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                UserPermission.objects.create(user=user, tournament=tournament, permission=permission)
                self.assertTrue(has_permission(user, permission, tournament))
                self.assertIsNone(cache.get(key))
                transaction.set_rollback(True)
        self.assertIsNone(cache.get(key))
