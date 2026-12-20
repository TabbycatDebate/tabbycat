import json

from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from utils.tests import CompletedTournamentTestMixin
from venues.models import Venue

from .mixins import LogActionMixin
from .models import ActionLogEntry

ActionType = ActionLogEntry.ActionType


class ActionLogTests(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user('log-admin', is_superuser=True)
        self.client.force_login(self.user)
        self.entries = ActionLogEntry.objects.filter(user=self.user, tournament=self.tournament)

    def test_dashboard_hides_decoded_names_when_codes_enabled(self):
        team = self.tournament.team_set.first()
        team.code_name = 'Code 42'
        team.save()
        self.tournament.preferences['ui_options__team_code_names'] = 'everywhere'
        entry = ActionLogEntry.objects.log(
            type=ActionType.TEAM_EDIT, tournament=self.tournament, content_object=team,
            user=self.user, object_repr='Decoded name', change_data={'items': [{
                'operation': 'deleted', 'content_type': 'adjallocation.adjudicatorteamconflict',
                'object_repr': 'Judge with Decoded name', 'object_id': 11,
            }]},
        )
        self.assertEqual(entry.serialize['param'], 'Code 42')
        self.assertNotIn('Decoded name', json.dumps(entry.serialize))

    def test_admin_room_history(self):
        request = RequestFactory().post('/')
        request.user = self.user
        model_admin = admin.site.get_model_admin(Venue)
        venue = Venue.objects.create(tournament=self.tournament, name='Hall', priority=1)
        model_admin.log_addition(request, venue, [{'added': {}}])
        model_admin.log_change(request, venue, [{'changed': {'fields': ['Priority']}}])
        model_admin.log_deletions(request, [venue])
        venue.delete()

        entries = self.entries.filter(agent=ActionLogEntry.Agent.DB)
        self.assertEqual(entries.get(type=ActionType.VENUE_CREATE).change_data, {'version': 1, 'added': 1})
        self.assertEqual(entries.get(type=ActionType.VENUE_EDIT).change_data, {'version': 1, 'changed_fields': ['Priority']})
        self.assertEqual(entries.get(type=ActionType.VENUE_DELETE).serialize['param'], 'Hall')

    def test_global_room_is_not_logged_against_a_tournament(self):
        request = RequestFactory().post('/')
        request.user = self.user
        venue = Venue.objects.create(name='Shared', priority=1)
        admin.site.get_model_admin(Venue).log_addition(request, venue, [{'added': {}}])
        self.assertFalse(ActionLogEntry.objects.filter(user=self.user).exists())

    def test_form_changes(self):
        class NameForm(forms.Form):
            name = forms.CharField()

        mixin = LogActionMixin()
        self.assertEqual(mixin.get_change_data_from_form(NameForm({'name': 'Hall'})), {'changed_fields': ['name']})
        self.assertIsNone(mixin.get_change_data_from_form(NameForm({})))
