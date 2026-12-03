import json

from django.conf import settings
from django.core.cache import cache

from tournaments.cache import invalidate_public_pages

from .tables import build_public_draw_table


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
    invalidate_public_pages(round.tournament.slug, 'draw')
