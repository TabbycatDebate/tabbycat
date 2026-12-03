import json
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import cache_page
from django.views.decorators.vary import vary_on_cookie

from .tables import build_public_draw_table


def draw_page_token_key(tournament_slug):
    return f'public-draw-pages:{tournament_slug}'


def invalidate_draw_pages(tournament_slug):
    cache.set(draw_page_token_key(tournament_slug), uuid4().hex, None)


def draw_table_key(round_id):
    return f'public-draw-table:{round_id}'


def update_draw_publication(round):
    key = draw_table_key(round.pk)
    timeout = settings.PUBLIC_FAST_CACHE_TIMEOUT
    if round.draw_released_for_public and timeout > 0:
        debates = list(round.debate_set_with_prefetches())
        # The release request's active locale supplies the table language for all readers.
        snapshot = (round.draw_status, json.dumps(build_public_draw_table(round, debates)))
        cache.set(key, snapshot, timeout=timeout)
    else:
        cache.delete(key)
    slug = round.tournament.slug
    transaction.on_commit(lambda: invalidate_draw_pages(slug))


class DrawPageCacheMixin:
    """Use one tournament-wide prefix for every Django draw page cache variant."""

    def get_draw_page_cache_state(self):
        return ''

    def get(self, request, *args, **kwargs):
        view = super().get
        # The footer's language form needs a CSRF cookie before its HTML can be reused.
        if not request.user.is_authenticated and request.META.get('CSRF_COOKIE'):
            slug = self.tournament.slug
            token = cache.get_or_set(draw_page_token_key(slug), lambda: uuid4().hex, None)
            prefix = f'{slug}:{token}:{self.get_draw_page_cache_state()}'
            view = cache_page(settings.PUBLIC_FAST_CACHE_TIMEOUT, key_prefix=prefix)(vary_on_cookie(view))
        response = view(request, *args, **kwargs)

        # Keep the copy in Django's cache while asking browsers to recheck on every visit.
        if hasattr(response, 'add_post_render_callback') and not response.is_rendered:
            response.add_post_render_callback(add_never_cache_headers)
        else:
            add_never_cache_headers(response)
        return response
