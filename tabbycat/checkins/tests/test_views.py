from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase

from checkins.models import Event, PersonIdentifier
from checkins.utils import multi_checkin
from participants.models import Adjudicator
from users.models import UserPermission
from users.permissions import Permission
from utils.misc import reverse_tournament
from utils.tests import AdminTournamentViewSimpleLoadTestMixin, AssistantTournamentViewSimpleLoadTestMixin, ConditionalTournamentViewSimpleLoadTestMixin


class CheckinTooltipTest(SimpleTestCase):
    def test_names_and_barcodes_are_escaped_in_html_tooltips(self):
        speaker = SimpleNamespace(
            checkin_identifier=SimpleNamespace(barcode='<123>'),
            get_public_name=lambda tournament: '<b>A & B</b>',
        )
        team = SimpleNamespace(speaker_set=SimpleNamespace(all=lambda: [speaker]))

        multi_checkin(team, [], SimpleNamespace(pref=lambda key: 2))

        self.assertIn('&lt;b&gt;A &amp; B&lt;/b&gt;', team.checked_tooltip)
        self.assertIn('&lt;123&gt;', speaker.checked_tooltip)
        self.assertEqual(speaker.barcode, '<123>')


class AdminCheckInPreScanView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-checkin-prescan'


class AssistantCheckInPreScanView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-checkin-prescan'


class AdminCheckInPeopleStatusView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-people-statuses'

    def test_participant_self_checkin_status_matches_tournament_preference(self):
        for enabled, label, alert_class in [
            (True, 'Enabled', 'alert-success'),
            (False, 'Disabled', 'alert-warning'),
        ]:
            with self.subTest(enabled=enabled):
                self.tournament.preferences['data_entry__public_checkins_submit'] = enabled
                cache.clear()
                self.authenticate()
                response = self.client.get(self.reverse_url(self.view_name))

                self.assertResponseOK(response)
                self.assertContains(response, 'Participant self-check-in')
                self.assertContains(response, label)
                self.assertContains(response, f'class="alert {alert_class} py-2 d-flex')
                self.assertContains(response, 'role="status"')
                self.assertContains(response, 'name="participant_self_checkin_enabled"')
                self.assertContains(response, 'data-saving-text="Saving…"')

    def test_authorized_user_can_enable_and_disable_self_checkin(self):
        user = get_user_model().objects.create_user(username='checkin_settings_editor')
        UserPermission.objects.create(
            user=user,
            tournament=self.tournament,
            permission=Permission.VIEW_CHECKIN,
        )
        UserPermission.objects.create(
            user=user,
            tournament=self.tournament,
            permission=Permission.EDIT_SETTINGS,
        )
        self.client.force_login(user)

        for enabled in ('true', 'false'):
            response = self.client.post(
                self.reverse_url(self.view_name),
                {'participant_self_checkin_enabled': enabled},
            )
            self.assertRedirects(response, self.reverse_url(self.view_name))
            self.assertEqual(
                self.tournament.preferences['data_entry__public_checkins_submit'],
                enabled == 'true',
            )
            refreshed = self.client.get(self.reverse_url(self.view_name))
            self.assertContains(refreshed, 'Enabled' if enabled == 'true' else 'Disabled')

    def test_user_without_settings_permission_cannot_modify_self_checkin(self):
        user = get_user_model().objects.create_user(username='checkin_viewer')
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.VIEW_CHECKIN)
        self.client.force_login(user)

        response = self.client.get(self.reverse_url(self.view_name))

        self.assertContains(response, 'Participant self-check-in')
        self.assertNotContains(response, 'name="participant_self_checkin_enabled"')

        response = self.client.post(
            self.reverse_url(self.view_name),
            {'participant_self_checkin_enabled': 'true'},
        )

        self.assertResponsePermissionDenied(response)
        self.assertFalse(self.tournament.pref('public_checkins_submit'))

    def test_status_reflects_changes_saved_in_tournament_settings(self):
        cache.clear()
        self.authenticate()
        url = self.reverse_url(self.view_name)
        self.assertContains(self.client.get(url), 'Disabled')

        self.tournament.preferences['data_entry__public_checkins_submit'] = True
        cache.clear()
        self.authenticate()

        self.assertContains(self.client.get(url), 'Enabled')

    def test_self_checkin_update_requires_csrf_token(self):
        user = get_user_model().objects.create_user(username='checkin_csrf_editor')
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.VIEW_CHECKIN)
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.EDIT_SETTINGS)
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        url = self.reverse_url(self.view_name)
        client.get(url)

        response = client.post(url, {'participant_self_checkin_enabled': 'true'})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.tournament.pref('public_checkins_submit'))

    def test_self_checkin_setting_is_isolated_to_the_requested_tournament(self):
        user = get_user_model().objects.create_user(username='checkin_one_tournament_editor')
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.EDIT_SETTINGS)
        other_tournament = self.tournament.__class__.objects.create(name='Other tournament', slug='other-checkins')
        self.client.force_login(user)

        response = self.client.post(
            reverse_tournament('admin-people-statuses', other_tournament),
            {'participant_self_checkin_enabled': 'true'},
        )

        self.assertResponsePermissionDenied(response)
        self.assertFalse(other_tournament.pref('public_checkins_submit'))

    def test_preference_controls_participant_private_url_checkin(self):
        adjudicator = Adjudicator.objects.create(
            tournament=self.tournament,
            name='Private URL check-in test',
            url_key='checkin-toggle-test-key',
        )
        identifier = PersonIdentifier.objects.create(person=adjudicator)
        submit_url = reverse_tournament(
            'checkins-public-submit', self.tournament, kwargs={'url_key': adjudicator.url_key},
        )
        self.client.logout()

        self.tournament.preferences['data_entry__public_checkins_submit'] = False
        self.assertEqual(self.client.post(submit_url, {'action': 'checkin'}).status_code, 403)
        self.assertFalse(Event.objects.filter(identifier=identifier).exists())

        self.tournament.preferences['data_entry__public_checkins_submit'] = True
        cache.clear()
        response = self.client.post(submit_url, {'action': 'checkin'})

        self.assertIn(response.status_code, (301, 302))
        self.assertTrue(Event.objects.filter(identifier=identifier, tournament=self.tournament).exists())

    def test_status_is_not_available_without_view_checkin_permission(self):
        user = get_user_model().objects.create_user(username='checkin_non_viewer')
        self.client.force_login(user)

        response = self.client.get(self.reverse_url(self.view_name))

        self.assertResponsePermissionDenied(response)


class AssistantCheckInPeopleStatusView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-people-statuses'

    def test_assistant_cannot_modify_participant_self_checkin_setting(self):
        user = get_user_model().objects.create_user(username='checkin_assistant')
        self.client.force_login(user)

        response = self.client.get(self.reverse_url(self.view_name))

        self.assertResponseOK(response)
        self.assertNotContains(response, 'Participant self-check-in')
        response = self.client.post(
            reverse_tournament('admin-people-statuses', self.tournament),
            {'participant_self_checkin_enabled': 'true'},
        )
        self.assertResponsePermissionDenied(response)


class AdminCheckInVenuesStatusView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-venues-statuses'


class AssistantCheckInVenuesStatusView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-venues-statuses'


class AdminCheckInIdentifiersView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-checkin-identifiers'


class AssistantCheckInIdentifiersView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-checkin-identifiers'


class AdminCheckInSpeakersPrintablesView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-checkin-print'
    view_reverse_kwargs = {'kind': 'speakers'}


class AssistantCheckInSpeakersPrintablesView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-checkin-print'
    view_reverse_kwargs = {'kind': 'speakers'}


class AdminCheckInAdjudicatorsPrintablesView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-checkin-print'
    view_reverse_kwargs = {'kind': 'adjudicators'}


class AssistantCheckInAdjudicatorsPrintablesView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-checkin-print'
    view_reverse_kwargs = {'kind': 'adjudicators'}


class AdminCheckInVenuesPrintablesView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'admin-checkin-print'
    view_reverse_kwargs = {'kind': 'venues'}


class AssistantCheckInVenuesPrintablesView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-checkin-print'
    view_reverse_kwargs = {'kind': 'venues'}


class PublicCheckInStatusViewTest(ConditionalTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'checkins-public-status'
    view_toggle_preference = 'public_features__public_checkins'

    def test_breaking_fields_follow_public_break_preferences(self):
        self.tournament.preferences[self.view_toggle_preference] = True
        for teams_public, adjs_public in [(False, False), (True, False), (False, True), (True, True)]:
            with self.subTest(teams_public=teams_public, adjs_public=adjs_public):
                self.tournament.preferences['public_features__public_breaking_teams'] = teams_public
                self.tournament.preferences['public_features__public_breaking_adjs'] = adjs_public
                response = self.get_response()
                self.assertResponseOK(response)
                for context_key, is_public in [('speakers', teams_public), ('adjudicators', adjs_public)]:
                    people = response.context['checkin_data'][context_key]
                    self.assertTrue(people)
                    for person in people:
                        self.assertEqual('breaking' in person, is_public)
                    if is_public:
                        self.assertTrue(any(person['breaking'] for person in people))

# These require the ability to test POST views
# class AdminCheckInSpeakersGenerateView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
#     view_name = 'admin-checkin-generate'
#     view_reverse_kwargs = {'kind': 'speakers'}
#
# class AdminCheckInAdjudicatorsGenerateView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
#     view_name = 'admin-checkin-generate'
#     view_reverse_kwargs = {'kind': 'adjudicators'}
#
# class AdminCheckInVenuesGenerateView(AdminTournamentViewSimpleLoadTestMixin, TestCase):
#     view_name = 'admin-checkin-generate'
#     view_reverse_kwargs = {'kind': 'venues'}
