import json
from unittest.mock import Mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase

from actionlog.consumers import ActionLogEntryConsumer
from actionlog.models import ActionLogEntry
from actionlog.visibility import ACTIONS, SUPERUSER_ONLY, visible_actions
from users.models import Group, Membership
from users.permissions import Permission
from utils.tests import CompletedTournamentTestMixin

Action = ActionLogEntry.ActionType


class ActionHistoryTests(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user('history-reader')
        self.client.force_login(self.user)
        self.history = self.reverse_url('tournament-action-history')
        self.home = self.reverse_url('tournament-admin-home')

    def grant(self, permission):
        self.user.userpermission_set.create(tournament=self.tournament, permission=permission)

    def log(self, action=Action.TOURNAMENT_EDIT, **kwargs):
        return ActionLogEntry.objects.log(type=action, user=self.user, tournament=self.tournament, **kwargs)

    def test_requires_log_access(self):
        self.assertNotContains(self.client.get(self.home), 'history-url=')
        self.assertEqual(self.client.get(self.history).status_code, 403)
        self.assertEqual(self.client.get(self.reverse_url('api-actionlogentry-list')).status_code, 403)

    def test_mixed_edits_and_formset_references(self):
        self.grant(Permission.VIEW_ACTIONLOGENTRIES)
        self.grant(Permission.VIEW_TEAMS)
        self.grant(Permission.VIEW_SETTINGS)
        team = self.tournament.team_set.first()
        allowed = self.log(Action.TEAM_EDIT, content_object=team, change_data={'changed_fields': ['short_name']})
        self.log(Action.TEAM_EDIT, content_object=team, change_data={'changed_fields': ['name', 'institution_conflicts']})
        self.log(Action.TEAM_EDIT, content_object=team, change_data={'changed_fields': ['name', 'venue_constraints']})
        self.log(Action.SPEAKER_EDIT, change_data={'changed_fields': ['name', 'email']})
        self.log(change_data={'items': [{
            'operation': 'deleted', 'content_type': 'adjallocation.adjudicatorinstitutionconflict',
            'object_id': 1, 'object_repr': 'Private',
        }]})
        response = self.client.get(self.history)
        self.assertEqual([a['id'] for a in response.context['actions']], [allowed.pk])

    def test_filtered_history(self):
        self.grant(Permission.VIEW_ACTIONLOGENTRIES)
        self.grant(Permission.VIEW_SETTINGS)
        first = self.log()
        for _ in range(50):
            last = self.log()
        self.log(agent=ActionLogEntry.Agent.API)
        self.log(Action.ROUND_EDIT)
        params = {'agent': 'w', 'type': Action.TOURNAMENT_EDIT, 'user': 'READER'}
        response = self.client.get(self.history, params)
        self.assertContains(response, 'page=2')
        self.assertEqual(len(response.context['actions']), 50)
        self.assertEqual(response.context['actions'][0]['id'], last.pk)
        response = self.client.get(self.history, {**params, 'page': 2})
        self.assertEqual([a['id'] for a in response.context['actions']], [first.pk])
        self.assertContains(self.client.get(self.history, {'user': 'nobody'}), 'No matching actions')

    def test_conflicts_filtered_across_surfaces(self):
        self.grant(Permission.VIEW_ACTIONLOGENTRIES)
        self.grant(Permission.VIEW_SETTINGS)
        self.grant(Permission.VIEW_ADJ_ADJ_CONFLICTS)
        allowed = self.log(Action.CONFLICTS_ADJ_ADJ_EDIT)
        hidden = self.log(Action.CONFLICTS_ADJ_TEAM_EDIT, object_repr='Private entry')
        self.log(Action.CONFLICTS_ADJ_INST_EDIT)
        self.log(Action.CONFLICTS_TEAM_INST_EDIT)
        self.log(change_data={'related_objects': [{
            'content_type': 'adjallocation.adjudicatorteamconflict', 'object_id': 4, 'object_repr': 'Private entry',
        }]})
        home = self.client.get(self.home)
        self.assertContains(home, self.history)
        self.assertEqual([a['id'] for a in json.loads(home.context['initialActions'])], [allowed.pk])
        history = self.client.get(self.history)
        self.assertNotContains(history, 'Private entry')
        self.assertEqual([a['id'] for a in history.context['actions']], [allowed.pk])
        entries = self.client.get(self.reverse_url('api-actionlogentry-list')).json()
        self.assertEqual([a['id'] for a in entries], [allowed.pk])
        self.assertEqual(self.client.get(self.reverse_url('api-actionlogentry-detail', pk=hidden.pk)).status_code, 404)
        request = RequestFactory().get('/')
        request.user = self.user
        self.assertEqual(list(admin.site._registry[ActionLogEntry].get_queryset(request)), [allowed])
        consumer = ActionLogEntryConsumer()
        consumer.scope = {'user': self.user, 'url_route': {'kwargs': {'tournament_slug': self.tournament.slug}}}
        consumer.send_json = Mock()
        for entry in (hidden, allowed):
            consumer.action_created({'data': entry.serialize})
        self.user.userpermission_set.get(permission=Permission.VIEW_ADJ_ADJ_CONFLICTS).delete()
        consumer.action_created({'data': allowed.serialize})
        consumer.send_json.assert_called_once_with({'type': 'send_json', 'data': allowed.serialize})

    def test_all_action_types_have_an_explicit_policy(self):
        actions = [action for group in ACTIONS.values() for action in group]
        self.assertCountEqual(actions + list(SUPERUSER_ONLY), list(Action))
        self.grant(Permission.VIEW_ACTIONLOGENTRIES)
        ActionLogEntry.objects.bulk_create([
            ActionLogEntry(type=action, tournament=self.tournament, user=self.user)
            for action in [*Action, 'unknown']
        ])
        self.assertFalse(visible_actions(self.user, self.tournament).exists())
        group = Group.objects.create(tournament=self.tournament, name='Readers')
        Membership.objects.create(group=group, user=self.user)
        for permission, expected in ACTIONS.items():
            with self.subTest(permission=permission):
                group.permissions = [permission]
                group.save()
                entries = visible_actions(self.user, self.tournament)
                self.assertCountEqual(entries.values_list('type', flat=True), expected)
        self.user.is_superuser = True
        self.assertEqual(visible_actions(self.user, self.tournament).count(), len(Action) + 1)

    def test_permissions_do_not_cross_tournaments(self):
        other = type(self.tournament).objects.create(slug='elsewhere', name='Elsewhere')
        self.grant(Permission.VIEW_ACTIONLOGENTRIES)
        self.user.userpermission_set.create(permission=Permission.VIEW_MOTION, tournament=other)
        self.log(Action.MOTION_EDIT)
        ActionLogEntry.objects.log(tournament=other, type=Action.MOTION_EDIT, user=self.user)
        self.assertFalse(visible_actions(self.user).exists())
        self.assertFalse(self.client.get(self.history).context['actions'])

    def test_restricted_history_and_api_pagination(self):
        self.grant(Permission.VIEW_ACTIONLOGENTRIES)
        self.grant(Permission.VIEW_EVENTS)
        allowed = self.log(Action.SCHEDULE_EVENT_EDIT)
        self.log(Action.MOTION_EDIT, object_repr='Secret motion')
        self.log(Action.BALLOT_CONFIRM)
        self.log(Action.FEEDBACK_SUBMIT)
        self.log(Action.SCHEDULE_EVENT_EDIT, change_data={'related_objects': [{
            'content_type': 'motions.motion', 'object_id': 1, 'object_repr': 'Secret motion',
        }]})
        response = self.client.get(self.history)
        self.assertNotContains(response, 'Secret motion')
        self.assertEqual(response.context['page'].paginator.count, 1)
        self.assertEqual(json.loads(self.client.get(self.home).context['initialActions'])[0]['id'], allowed.pk)
        url = self.reverse_url('api-actionlogentry-list')
        response = self.client.get(url, {'ordering': '-timestamp', 'limit': 1})
        self.assertEqual([entry['id'] for entry in response.json()], [allowed.pk])
        self.assertNotIn('next', response.get('Link', ''))
        self.assertEqual(self.client.get(url, {'type': Action.MOTION_EDIT}).json(), [])
