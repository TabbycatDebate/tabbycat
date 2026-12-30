from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from checkins.utils import multi_checkin
from users.models import UserPermission
from users.permissions import Permission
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
        self.authenticate()

        for enabled, label, alert_class in [
            (True, 'Enabled', 'alert-success'),
            (False, 'Disabled', 'alert-warning'),
        ]:
            with self.subTest(enabled=enabled):
                self.tournament.preferences['data_entry__public_checkins_submit'] = enabled
                response = self.get_response()

                self.assertResponseOK(response)
                self.assertContains(response, 'Participant self-check-in')
                self.assertContains(response, label)
                self.assertContains(response, f'class="alert {alert_class} py-2"')
                self.assertContains(response, 'role="status"')

    def test_status_is_available_to_users_with_view_checkin_permission(self):
        user = get_user_model().objects.create_user(username='checkin_viewer')
        UserPermission.objects.create(
            user=user,
            tournament=self.tournament,
            permission=Permission.VIEW_CHECKIN,
        )
        self.client.force_login(user)

        response = self.get_response()

        self.assertResponseOK(response)
        self.assertContains(response, 'Participant self-check-in')
        self.assertContains(response, 'Disabled')

    def test_status_is_not_available_without_view_checkin_permission(self):
        user = get_user_model().objects.create_user(username='checkin_non_viewer')
        self.client.force_login(user)

        response = self.get_response()

        self.assertResponsePermissionDenied(response)


class AssistantCheckInPeopleStatusView(AssistantTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'assistant-people-statuses'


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
