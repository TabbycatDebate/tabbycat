import json

from django import forms
from django.contrib.auth import get_user_model
from django.test import TestCase

from utils.tests import CompletedTournamentTestMixin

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

    def test_form_changes(self):
        class NameForm(forms.Form):
            name = forms.CharField()

        mixin = LogActionMixin()
        self.assertEqual(mixin.get_change_data_from_form(NameForm({'name': 'Hall'})), {'changed_fields': ['name']})
        self.assertIsNone(mixin.get_change_data_from_form(NameForm({})))
