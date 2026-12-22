from functools import partial

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction


def send_on_commit(channel, message):
    """Queue a worker job only once its inputs are committed."""
    transaction.on_commit(partial(async_to_sync(get_channel_layer().send), channel, message))


def group_send_on_commit(group, message):
    """Broadcast committed changes without failing the request if a listener is unavailable."""
    transaction.on_commit(partial(async_to_sync(get_channel_layer().group_send), group, message), robust=True)
