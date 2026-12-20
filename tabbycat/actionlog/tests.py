import json

from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from adjfeedback.models import AdjudicatorFeedback
from draw.models import DebateTeam
from participants.models import Adjudicator
from utils.tests import CompletedTournamentTestMixin
from venues.models import Venue, VenueCategory

from .mixins import LogActionMixin
from .models import ActionLogEntry

ActionType = ActionLogEntry.ActionType


class ActionLogTests(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user('log-admin', is_superuser=True)
        self.client.force_login(self.user)
        self.entries = ActionLogEntry.objects.filter(user=self.user, tournament=self.tournament)

    def test_api_room_history(self):
        response = self.client.post(
            self.reverse_url('api-venue-list'), {'name': 'Hall', 'priority': 1}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        venue = Venue.objects.get(tournament=self.tournament, name='Hall')
        url = self.reverse_url('api-venue-detail', pk=venue.pk)
        response = self.client.patch(url, {'name': 'Auditorium', 'priority': '1'}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        created = self.entries.get(type=ActionType.VENUE_CREATE)
        self.assertEqual(created.object_repr, 'Hall')
        self.assertEqual(created.serialize['param'], 'Hall')
        edited = self.entries.get(type=ActionType.VENUE_EDIT)
        self.assertEqual(edited.change_data, {'version': 1, 'changed_fields': ['name']})

        self.assertEqual(self.client.delete(url).status_code, 204)
        deleted = self.entries.get(type=ActionType.VENUE_DELETE)
        self.assertEqual(deleted.agent, ActionLogEntry.Agent.API)
        self.assertEqual(deleted.object_id, venue.pk)
        self.assertIsNone(deleted.content_object)
        self.assertEqual(deleted.serialize['param'], 'Auditorium')
        created.refresh_from_db()
        self.assertEqual(created.serialize['param'], 'Hall')

    def test_api_logs_only_changed_memberships(self):
        venue = Venue.objects.create(tournament=self.tournament, name='Hall', priority=1)
        categories = [VenueCategory.objects.create(tournament=self.tournament, name=name) for name in ['A', 'B']]
        venue.venuecategory_set.set(categories)
        url = self.reverse_url('api-venue-detail', pk=venue.pk)
        links = [self.reverse_url('api-venuecategory-detail', pk=category.pk) for category in reversed(categories)]

        def update(categories):
            response = self.client.patch(url, {'categories': categories, 'name': 'Hall'}, content_type='application/json')
            self.assertEqual(response.status_code, 200)

        update(links)
        self.assertFalse(self.entries.exists())
        update(links[:1])
        update(links[:1])
        self.assertEqual(self.entries.get().change_data, {'version': 1, 'changed_fields': ['venuecategory_set']})

    def test_api_normalized_fields_and_noop(self):
        venue = Venue.objects.create(tournament=self.tournament, name='Hall', priority=1)
        url = self.reverse_url('api-venue-detail', pk=venue.pk)
        data = {'name': ' Hall ', 'priority': '1', 'external_url': 'https://example.com/'}
        for _ in range(2):
            response = self.client.patch(url, data, content_type='application/json')
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.entries.get().change_data, {'version': 1, 'changed_fields': ['url']})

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

    def test_feedback_toggles(self):
        feedback = AdjudicatorFeedback.objects.create(
            adjudicator=Adjudicator.objects.filter(tournament=self.tournament).first(),
            source_team=DebateTeam.objects.filter(debate__round__tournament=self.tournament).first(),
            score=3, submitter_type=AdjudicatorFeedback.Submitter.TABROOM,
        )
        for action, field, enabled, disabled in [
            ('confirm', 'confirmed', ActionType.FEEDBACK_CONFIRM, ActionType.FEEDBACK_UNCONFIRM),
            ('ignore', 'ignored', ActionType.FEEDBACK_IGNORE, ActionType.FEEDBACK_UNIGNORE),
        ]:
            url = self.reverse_url(f'adjfeedback-{action}-feedback', feedback_id=feedback.pk)
            for _ in range(2):
                self.assertEqual(self.client.post(url).status_code, 302)
                feedback.refresh_from_db()
                entry = self.entries.latest('pk')
                self.assertEqual(entry.type, enabled if getattr(feedback, field) else disabled)
                self.assertEqual(entry.round, feedback.round)
                self.assertEqual(entry.content_object, feedback)

    def test_info_slide_release(self):
        url = self.reverse_url('motions-release-infoslides', round_seq=1)
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(self.entries.get().type, ActionType.INFO_SLIDE_RELEASE)

    def test_form_changes(self):
        class NameForm(forms.Form):
            name = forms.CharField()

        mixin = LogActionMixin()
        self.assertEqual(mixin.get_change_data_from_form(NameForm({'name': 'Hall'})), {'changed_fields': ['name']})
        self.assertIsNone(mixin.get_change_data_from_form(NameForm({})))
