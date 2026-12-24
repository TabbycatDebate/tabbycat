import json
from unittest.mock import AsyncMock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import RequestFactory, TestCase

from actionlog.mixins import LogActionMixin
from actionlog.models import ActionLogEntry
from draw.consumers import EditDebateOrPanelWorkerMixin
from utils.tests import CompletedTournamentTestMixin
from venues.models import Venue

ActionType = ActionLogEntry.ActionType


class LoggingTests(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user('logger', is_superuser=True)
        self.client.force_login(self.user)
        self.reference = {'content_type': 'venues.venue', 'object_id': 3, 'object_repr': 'Hall'}

    def log(self, **kwargs):
        return ActionLogEntry.objects.log(
            tournament=self.tournament, user=self.user, type=ActionType.TOURNAMENT_EDIT, **kwargs)

    def detail(self, entry):
        response = self.client.get(self.reverse_url('api-actionlogentry-detail', pk=entry.pk))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_versioned_schema_and_legacy_read(self):
        source = {'changed_fields': ['priority'], 'added': 1, 'deleted': 2, 'related_objects': [self.reference]}
        entry = self.log(change_data=source)
        self.assertNotIn('version', source)
        entry.refresh_from_db()
        self.assertEqual(entry.change_data, {'version': 1, **source})
        ActionLogEntry.objects.filter(pk=entry.pk).update(change_data=source)
        self.assertEqual(self.detail(entry)['change_data'], {'version': 1, **source})
        entry.refresh_from_db()
        self.assertEqual(entry.change_data, source)
        self.assertIsNone(self.log().change_data)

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
            {'added': '1'}, {'added': 1.0}, {'version': True, 'count': 1}, {'count': '2'},
            {'changed_fields': [123]}, {'changed_fields': ['  ']}, {'changed_fields': [None]},
            {'items': []}, {'related_objects': []}, {'items': [{**item, 'extra': 'unsafe'}]},
            {'items': [{**item, 'object_id': '3'}]}, {'items': [{**item, 'object_repr': 42}]},
            {'items': [{**item, 'changed_fields': [False]}]}, {'items': [{**item, 'content_type': ' venue '}]},
        ]
        with self.captureOnCommitCallbacks() as callbacks:
            for data in cases:
                with self.subTest(data=data), self.assertRaises(ValidationError) as error:
                    self.log(change_data=data)
                self.assertIn('change_data', error.exception.message_dict)
        self.assertFalse(callbacks)
        self.assertFalse(ActionLogEntry.objects.filter(user=self.user).exists())

    def test_unrecognized_metadata_is_not_exposed(self):
        entry = self.log()
        ActionLogEntry.objects.filter(pk=entry.pk).update(change_data={'version': 99, 'items': ['private']})
        entry.refresh_from_db()
        self.assertNotIn('items', entry.serialize)
        self.assertIsNone(self.detail(entry)['change_data'])

    @patch('actionlog.models.get_channel_layer')
    def test_all_writers_broadcast_once_after_commit(self, layer):
        send = layer.return_value.group_send = AsyncMock()
        request = RequestFactory().post('/')
        request.user = self.user
        view = LogActionMixin()
        view.request = request
        view.tournament = self.tournament
        venue = Venue.objects.create(tournament=self.tournament, name='Hall', priority=1)
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                view.log_action(type=ActionType.TOURNAMENT_EDIT)
                response = self.client.patch(self.reverse_url('api-venue-detail', pk=venue.pk),
                                             {'priority': 2}, content_type='application/json')
                self.assertEqual(response.status_code, 200)
                admin.site.get_model_admin(Venue).log_addition(request, venue, [{'added': {}}])
                EditDebateOrPanelWorkerMixin().log_action(
                    {'user_id': self.user.pk}, self.tournament.current_round, ActionType.ADJUDICATORS_SAVE)
                send.assert_not_awaited()
            send.assert_not_awaited()
        entries = ActionLogEntry.objects.filter(user=self.user).order_by('pk')
        self.assertEqual(entries.count(), 4)
        self.assertEqual([call.args[1]['data'] for call in send.await_args_list], [e.serialize for e in entries])
        self.assertTrue(all(call.args[0] == 'actionlogs_' + self.tournament.slug for call in send.await_args_list))

    def test_failed_api_deletion_does_not_leave_an_action(self):
        venue = Venue.objects.create(tournament=self.tournament, name='Hall', priority=1)
        url = self.reverse_url('api-venue-detail', pk=venue.pk)
        with self.captureOnCommitCallbacks() as callbacks:
            with patch.object(Venue, 'delete', side_effect=RuntimeError('deletion failed')) as delete:
                response = self.client.delete(url)
        delete.assert_called_once()
        self.assertEqual(response.status_code, 500)
        self.assertTrue(Venue.objects.filter(pk=venue.pk).exists())
        self.assertFalse(ActionLogEntry.objects.filter(user=self.user).exists())
        self.assertFalse(callbacks)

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

    @patch('actionlog.models.get_channel_layer')
    def test_late_team_redaction_is_consistent_and_does_not_mutate_history(self, layer):
        send = layer.return_value.group_send = AsyncMock()
        team = self.tournament.team_set.first()
        team.code_name = 'Code 42'
        team.save()
        ref = {'content_type': 'participants.team', 'object_id': team.pk, 'object_repr': 'Secret team'}
        data = {'items': [{**ref, 'operation': 'deleted'}], 'related_objects': [ref]}
        with self.captureOnCommitCallbacks(execute=True):
            entry = self.log(content_object=team, object_repr='Secret team', change_data=data)
            self.tournament.preferences['ui_options__team_code_names'] = 'everywhere'
        entry.refresh_from_db()
        live = send.await_args.args[1]['data']
        self.assertEqual(live, entry.serialize)
        self.assertEqual(live['param'], 'Code 42')
        self.assertNotIn('Secret team', json.dumps(live))
        detail = self.detail(entry)
        self.assertEqual(detail['object_repr'], live['param'])
        self.assertEqual(detail['change_data']['items'][0]['object_repr'], live['items'][0]['name'])
        self.assertNotIn('Secret team', json.dumps(detail))
        self.assertEqual(self.client.get(self.reverse_url('api-actionlogentry-list')).json()[0], detail)
        model_admin = admin.site.get_model_admin(ActionLogEntry)
        self.assertEqual(model_admin.snapshot(entry), 'Code 42')
        self.assertEqual(model_admin.changes(entry), detail['change_data'])
        self.assertEqual(entry.object_repr, 'Secret team')
        self.assertEqual(entry.change_data['items'][0]['object_repr'], 'Secret team')
        self.assertEqual(entry.change_data['related_objects'][0]['object_repr'], 'Secret team')

    def test_deleted_team_does_not_fall_back_to_decoded_snapshot(self):
        self.tournament.preferences['ui_options__team_code_names'] = 'everywhere'
        team = self.tournament.team_set.create(reference='Private')
        entry = self.log(content_object=team, object_repr='Private')
        team.delete()
        entry.refresh_from_db()
        self.assertNotIn('Private', json.dumps(entry.serialize))
        self.assertEqual(self.detail(entry)['object_repr'], entry.serialize['param'])

    def test_anonymous_participants_and_codes(self):
        adj = self.tournament.adjudicator_set.first()
        adj.code_name = 'Judge 12'
        adj.anonymous = False
        adj.save()
        self.tournament.preferences['ui_options__participant_code_names'] = 'everywhere'
        ref = {'content_type': 'participants.adjudicator', 'object_id': adj.pk, 'object_repr': adj.name}
        entry = self.log(content_object=adj, change_data={'related_objects': [ref]})
        self.assertEqual(entry.serialize['param'], 'Judge 12')
        self.assertEqual(self.detail(entry)['object_repr'], 'Judge 12')
        self.assertEqual(self.detail(entry)['change_data']['related_objects'][0]['object_repr'], 'Redacted')
        self.tournament.preferences['ui_options__participant_code_names'] = 'off'
        adj.anonymous = True
        adj.save()
        entry.refresh_from_db()
        self.assertEqual(entry.serialize['param'], 'Redacted')
        self.assertEqual(self.detail(entry)['object_repr'], 'Redacted')
        self.assertEqual(self.detail(entry)['change_data']['related_objects'][0]['object_repr'], 'Redacted')
        self.assertEqual(self.log(content_object=adj, object_repr=adj.name).object_repr, 'Redacted')

    def test_anonymous_actor_ip_is_never_broadcast(self):
        entry = ActionLogEntry.objects.log(tournament=self.tournament, ip_address='192.0.2.1', type=ActionType.TOURNAMENT_EDIT)
        self.assertNotIn(entry.ip_address, json.dumps(entry.serialize))
        self.assertNotIn('ip_address', self.detail(entry))
