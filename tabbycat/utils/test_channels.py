from unittest.mock import AsyncMock, patch

from django.db import transaction
from django.test import TransactionTestCase

from utils.channels import group_send_on_commit, send_on_commit


class ChannelDispatchTests(TransactionTestCase):

    @patch('utils.channels.get_channel_layer')
    def test_dispatch_waits_for_outer_commit(self, get_layer):
        layer = get_layer.return_value
        layer.send = AsyncMock()
        layer.group_send = AsyncMock()
        message = {'type': 'update'}
        with transaction.atomic():
            with transaction.atomic():
                send_on_commit('worker', message)
                group_send_on_commit('group', message)
            layer.send.assert_not_awaited()
            layer.group_send.assert_not_awaited()
        layer.send.assert_awaited_once_with('worker', message)
        layer.group_send.assert_awaited_once_with('group', message)

    @patch('utils.channels.get_channel_layer')
    def test_rollback_discards_messages(self, get_layer):
        layer = get_layer.return_value
        layer.send = AsyncMock()
        layer.group_send = AsyncMock()
        with transaction.atomic():
            send_on_commit('worker', {'type': 'update'})
            group_send_on_commit('group', {'type': 'update'})
            transaction.set_rollback(True)
        layer.send.assert_not_awaited()
        layer.group_send.assert_not_awaited()
