from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase

from utils.tests import CompletedTournamentTestMixin

from .models import ActionLogEntry

ActionType = ActionLogEntry.ActionType


class LoggingTests(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user('logger', is_superuser=True)
        self.client.force_login(self.user)
        self.reference = {'content_type': 'venues.venue', 'object_id': 3, 'object_repr': 'Hall'}

    def log(self, **kwargs):
        return ActionLogEntry.objects.log(
            tournament=self.tournament, user=self.user, type=ActionType.TOURNAMENT_EDIT, **kwargs)

    def test_invalid_data_is_rejected_before_save_or_notification(self):
        item = {**self.reference, 'operation': 'updated', 'changed_fields': ['priority']}
        cases = [
            [], {}, {'version': 2, 'added': 1}, {'changed_fields': 'name'},
            {'deleted': -1}, {'added': True}, {'changed_fields': ['name', 'name']},
            {'changed_fields': ['DELETE']}, {'values': {'password': 'unsafe'}},
            {'items': [{**item, 'operation': 'unknown'}]}, {'items': [{**item, 'object_id': None}]},
            {'items': [{**item, 'operation': 'deleted'}]}, {'items': [{**self.reference, 'operation': 'created'}]},
            {'items': [item], 'count': 2}, {'items': [item], 'changed_fields': ['name']},
            {'related_objects': [{**self.reference, 'extra': 'unsafe'}]},
        ]
        with self.captureOnCommitCallbacks() as callbacks:
            for data in cases:
                with self.subTest(data=data), self.assertRaises(ValidationError) as error:
                    self.log(change_data=data)
                self.assertIn('change_data', error.exception.message_dict)
        self.assertFalse(callbacks)
        self.assertFalse(ActionLogEntry.objects.filter(user=self.user).exists())

    @patch('actionlog.models.get_channel_layer')
    def test_rollback_and_global_events_do_not_broadcast(self, layer):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                entry = self.log()
                transaction.set_rollback(True)
            ActionLogEntry.objects.log(user=self.user, type=ActionType.TOURNAMENT_EDIT)
        self.assertFalse(ActionLogEntry.objects.filter(pk=entry.pk).exists())
        self.assertFalse(callbacks)
        layer.assert_not_called()
