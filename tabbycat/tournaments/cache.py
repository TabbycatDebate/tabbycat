from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import cache_page
from django.views.decorators.vary import vary_on_cookie


def public_page_token_key(tournament_slug, group):
    return f'public-{group}-pages:{tournament_slug}'


def invalidate_public_pages(tournament_slug, group):
    key = public_page_token_key(tournament_slug, group)
    transaction.on_commit(lambda: cache.set(key, uuid4().hex, None))


class PublicTournamentPageCacheMixin:
    """Cache all variants of a group of public pages under one tournament token."""

    def get_page_cache_state(self):
        return ''

    def get(self, request, *args, **kwargs):
        view = super().get
        # The footer's language form needs a CSRF cookie before its HTML can be reused.
        if not request.user.is_authenticated and request.META.get('CSRF_COOKIE'):
            slug = self.tournament.slug
            token_key = public_page_token_key(slug, self.page_cache_group)
            token = cache.get_or_set(token_key, lambda: uuid4().hex, None)
            prefix = f'{slug}:{token}:{self.get_page_cache_state()}'
            view = cache_page(settings.PUBLIC_FAST_CACHE_TIMEOUT, key_prefix=prefix)(vary_on_cookie(view))
        response = view(request, *args, **kwargs)

        # Keep the copy in Django's cache while asking browsers to recheck on every visit.
        if hasattr(response, 'add_post_render_callback') and not response.is_rendered:
            response.add_post_render_callback(add_never_cache_headers)
        else:
            add_never_cache_headers(response)
        return response
