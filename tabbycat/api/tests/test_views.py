import json
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.fields import DateTimeField
from rest_framework.response import Response
from rest_framework.test import APITestCase

from actionlog.models import ActionLogEntry
from adjallocation.models import PreformedPanel
from adjfeedback.models import AdjudicatorFeedback, AdjudicatorFeedbackQuestion
from availability.models import RoundAvailability
from availability.utils import set_availability
from breakqual.models import BreakingTeam
from checkins.models import Event, PersonIdentifier
from draw.models import TeamSideAllocation
from options.models import TournamentPreferenceModel
from participants.models import Adjudicator, Institution, RegistrationStatus, Speaker, Team, TournamentInstitution
from results.models import BallotSubmission, SpeakerScore
from tournaments.models import Round, Tournament
from users.models import UserPermission
from users.permissions import Permission
from utils.misc import reverse_tournament
from utils.tests import CompletedTournamentTestMixin, V1_ROOT_URL
from venues.models import Venue


class RootTests(APITestCase):

    def test_get_root(self):
        response = self.client.get(reverse('api-root'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {
            "_links": {"v1": V1_ROOT_URL},
            "timezone": settings.TIME_ZONE,
            "version": settings.TABBYCAT_VERSION,
            "version_name": settings.TABBYCAT_CODENAME,
        })

    def test_get_schema(self):
        response = self.client.get(reverse('api-schema'), HTTP_ACCEPT='application/vnd.oai.openapi+json')
        self.assertEqual(response.status_code, 200)
        paths = response.json()['paths']
        log_path = next(path for path in paths if path.endswith('/action-log'))
        params = {param['name'] for param in paths[log_path]['get']['parameters']}
        self.assertTrue({'type', 'agent', 'user', 'round', 'content_type', 'since', 'until', 'ordering', 'limit', 'offset'} <= params)
        schemas = response.json()['components']['schemas']
        self.assertIn('motions', schemas['Round']['properties'])
        change_data = schemas['ActionLogEntry']['properties']['change_data']
        self.assertTrue(change_data['nullable'])
        self.assertEqual(change_data['allOf'][0]['$ref'], '#/components/schemas/ActionChangeData')
        summary = schemas['ActionChangeData']
        self.assertEqual(summary['minProperties'], 2)
        version = summary['properties']['version']['allOf'][0]['$ref'].split('/')[-1]
        self.assertEqual(schemas[version]['enum'], [1])
        item = schemas['ActionChangeItem']
        for component in (summary, item, schemas['ActionObjectReference']):
            self.assertFalse(component['additionalProperties'])
        for field, target in (('items', 'ActionChangeItem'), ('related_objects', 'ActionObjectReference')):
            array = summary['properties'][field]
            self.assertEqual(array['minItems'], 1)
            self.assertEqual(array['items']['$ref'], '#/components/schemas/' + target)
        self.assertIn('object_repr', item['required'])
        self.assertTrue(item['properties']['changed_fields']['uniqueItems'])
        deleted, changed = item['oneOf']
        self.assertEqual(deleted['properties']['operation']['pattern'], '^deleted$')
        self.assertIn('changed_fields', deleted['not']['required'])
        self.assertEqual(changed['properties']['operation']['pattern'], '^(created|updated)$')
        self.assertIn('changed_fields', changed['required'])
        for participant in ('Speaker', 'Adjudicator'):
            for field in ('email', 'phone', 'url_key'):
                self.assertIn(field, schemas[participant]['properties'])

    def test_get_v1_root(self):
        response = self.client.get(reverse('api-v1-root'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {
            "_links": {
                "tournaments": V1_ROOT_URL + "/tournaments",
                "institutions": V1_ROOT_URL + "/institutions",
                "users": V1_ROOT_URL + "/users",
            },
        })


class APIExceptionHandlerTests(CompletedTournamentTestMixin, APITestCase):

    def test_unhandled_exception_returns_json_and_rolls_back(self):
        def fail_after_write(*args, **kwargs):
            get_user_model().objects.create(username='rolled-back')
            raise RuntimeError('deliberate failure')

        with (
            patch('api.views.TournamentViewSet.list', side_effect=fail_after_write),
            self.assertLogs('django.request', level='ERROR'),
            self.assertLogs('api.exceptions', level='ERROR'),
        ):
            response = self.client.get(reverse('api-tournament-list'))
        self.assertFalse(get_user_model().objects.filter(username='rolled-back').exists())
        self.assertEqual(response.status_code, 500)
        self.assertIn('application/json', response['Content-Type'])
        payload = json.loads(response.content)
        self.assertIn('detail', payload)


class TournamentViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def test_get_tournament_list(self):
        response = self.client.get(reverse('api-tournament-list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)

    def test_get_tournament_detail(self):
        response = self.client.get(self.reverse_url('api-tournament-detail'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.tournament.id)

    def test_tournament_writes_require_staff(self):
        list_url = reverse('api-tournament-list')
        detail_url = self.reverse_url('api-tournament-detail')
        write_actions = (
            (self.client.post, list_url, 'create'),
            (self.client.post, detail_url, 'update'),
            (self.client.patch, detail_url, 'partial_update'),
            (self.client.delete, detail_url, 'destroy'),
        )
        user_model = get_user_model()
        for user, expected_status in ((None, 401), (user_model(), 403), (user_model(is_staff=True), 204)):
            self.client.force_authenticate(user=user)
            for request, url, action in write_actions:
                with self.subTest(action=action, expected_status=expected_status):
                    with patch(f'api.views.TournamentViewSet.{action}', return_value=Response(status=204)):
                        self.assertEqual(request(url).status_code, expected_status)


class GlobalInstitutionViewsetTests(APITestCase):

    def test_list_global_institutions_requires_staff(self):
        url = reverse('api-global-institution-list')
        user_model = get_user_model()
        for user, expected_status in ((None, 401), (user_model(), 403), (user_model(is_staff=True), 200)):
            with self.subTest(expected_status=expected_status):
                self.client.force_authenticate(user=user)
                self.assertEqual(self.client.get(url).status_code, expected_status)

    def test_global_institutions_exclude_venue_constraints(self):
        self.client.force_authenticate(user=get_user_model()(is_staff=True))
        institution = Institution.objects.create(name='Test University', code='Test')
        tournament = Tournament.objects.create(slug='test-tournament')
        category = tournament.venuecategory_set.create(name='Accessible')
        constraint = institution.venue_constraints.create(category=category, priority=1)
        detail_url = reverse('api-global-institution-detail', kwargs={'pk': institution.pk})

        response = self.client.get(reverse('api-global-institution-list'))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('venue_constraints', response.data[0])
        response = self.client.patch(detail_url, {'venue_constraints': [{'priority': 2}]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('venue_constraints', response.data)
        constraint.refresh_from_db()
        self.assertEqual(constraint.priority, 1)


class UserViewsetTests(APITestCase):

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=get_user_model()(is_staff=True))
        self.tournament = Tournament.objects.create(slug='test-tournament')
        self.other_tournament = Tournament.objects.create(slug='other-tournament')
        self.tournament_url = 'http://testserver' + reverse('api-tournament-detail', kwargs={'tournament_slug': self.tournament.slug})
        self.other_tournament_url = 'http://testserver' + reverse('api-tournament-detail', kwargs={'tournament_slug': self.other_tournament.slug})
        self.group = self.tournament.group_set.create(name='Tab team')
        self.group_url = 'http://testserver' + reverse('api-group-detail', kwargs={'tournament_slug': self.tournament.slug, 'pk': self.group.pk})

    def test_create_user_with_tournament_assignments(self):
        response = self.client.post(reverse('api-user-list'), {
            'username': 'new-user',
            'password': 'test-password',
            'tournaments': [
                {'tournament': self.tournament_url, 'groups': [self.group_url]},
                {'tournament': self.other_tournament_url, 'permissions': [Permission.VIEW_TEAMS]},
            ],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        user = get_user_model().objects.get(pk=response.data['id'])
        self.assertEqual(list(user.group_set.all()), [self.group])
        self.assertEqual(user.userpermission_set.get().tournament, self.other_tournament)
        self.assertCountEqual(response.data['tournaments'], [
            {'tournament': self.tournament_url, 'groups': [self.group_url], 'permissions': []},
            {'tournament': self.other_tournament_url, 'groups': [], 'permissions': [Permission.VIEW_TEAMS]},
        ])

    def test_reject_group_outside_assigned_tournament(self):
        wrong_slug_url = 'http://testserver' + reverse('api-group-detail', kwargs={
            'tournament_slug': self.other_tournament.slug, 'pk': self.group.pk,
        })
        for tournament_url, group_url in ((self.other_tournament_url, self.group_url), (self.tournament_url, wrong_slug_url)):
            with self.subTest(tournament=tournament_url, group=group_url):
                response = self.client.post(reverse('api-user-list'), {
                    'username': 'new-user',
                    'password': 'test-password',
                    'tournaments': [{'tournament': tournament_url, 'groups': [group_url]}],
                }, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('groups', response.data['tournaments'][0])
                self.assertFalse(get_user_model().objects.filter(username='new-user').exists())

    def test_reject_tournament_assignments_on_user_update(self):
        user = get_user_model().objects.create_user(username='existing-user')
        response = self.client.patch(reverse('api-user-detail', kwargs={'pk': user.pk}), {
            'tournaments': [{'groups': [self.group_url]}],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('tournaments', response.data)


class ParticipantNameValidationTests(CompletedTournamentTestMixin, APITestCase):

    def test_create_participant_with_overlong_name(self):
        self.client.login(username="admin", password="admin")
        team = self.tournament.team_set.first()
        payloads = {
            'adjudicator': {
                'institution': None,
                'institution_conflicts': [],
                'team_conflicts': [],
                'adjudicator_conflicts': [],
            },
            'speaker': {
                'team': 'http://testserver' + self.reverse_url('api-team-detail', pk=team.pk),
                'categories': [],
            },
        }
        for participant, payload in payloads.items():
            with self.subTest(participant=participant):
                response = self.client.post(self.reverse_url(f'api-{participant}-list'), {
                    **payload,
                    'name': 'a' * 71,
                }, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertEqual(set(response.data), {'name'})
                self.assertEqual(response.data['name'][0].code, 'max_length')


class MotionViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def test_no_public_access_preferences(self):
        self.tournament.preferences['public_features__public_motions'] = False
        self.tournament.preferences['tab_release__motion_tab_released'] = False
        response = self.client.get(reverse('api-motion-list', kwargs={'tournament_slug': self.tournament.slug}))
        self.assertEqual(response.status_code, 401)

    def test_exclude_unreleased_public(self):
        self.tournament.round_set.filter(seq=1).update(motions_status=Round.MotionsStatus.MOTIONS_RELEASED)

        self.tournament.preferences['public_features__public_motions'] = True
        self.tournament.preferences['tab_release__motion_tab_released'] = False
        response = self.client.get(reverse('api-motion-list', kwargs={'tournament_slug': self.tournament.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 3)
        for motion in response.data:
            self.assertEqual(len(motion['rounds']), 1)
        self.tournament.round_set.filter(seq=1).update(motions_status=Round.MotionsStatus.NOT_RELEASED) # Reset

    def test_include_unreleased_tab_public(self):
        self.tournament.preferences['public_features__public_motions'] = False
        self.tournament.preferences['tab_release__motion_tab_released'] = True
        response = self.client.get(reverse('api-motion-list', kwargs={'tournament_slug': self.tournament.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 18)  # 6 rounds * 3 motions/round

    def test_unauthorized_motion_detail(self):
        self.tournament.preferences['public_features__public_motions'] = True
        self.tournament.preferences['tab_release__motion_tab_released'] = False
        # Motion with id exists
        response = self.client.get(reverse('api-motion-detail', kwargs={'tournament_slug': self.tournament.slug, 'pk': 1}))
        self.assertEqual(response.status_code, 404)


class RoundViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        self.round_seq = 1
        super().setUp()

    def test_get_round_list(self):
        self.round_seq = None  # Unset since it isn't used for list
        response = self.client.get(self.reverse_url('api-round-list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 10)

    def test_get_paginated_round_list(self):
        self.round_seq = None  # Unset since it isn't used for list
        response = self.client.get(self.reverse_url('api-round-list'), {'limit': 100, 'offset': 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 10)

    def test_redaction_for_unprivileged_user(self):
        self.client.force_authenticate(get_user_model().objects.create_user('outsider'))
        self.assertEqual(self.round.motions_status, Round.MotionsStatus.NOT_RELEASED)
        response = self.client.get(self.reverse_url('api-round-detail'))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('motions', response.data)

    def test_get_round_detail(self):
        response = self.client.get(self.reverse_url('api-round-detail'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.round.id)

    def test_patch_round_detail(self):
        # Ensure the test will be valid first
        self.assertEqual(self.round.motions_status, Round.MotionsStatus.NOT_RELEASED)

        self.client.login(username="admin", password="admin")

        response = self.client.patch(
            self.reverse_url('api-round-detail'),
            json.dumps({"motions_released": True}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['motions_released'], True)
        self.round.refresh_from_db()
        self.assertEqual(self.round.motions_status, Round.MotionsStatus.MOTIONS_RELEASED)

    def test_post_round_detail(self):
        # Ensure the test will be valid first
        self.assertEqual(self.round.silent, False)

        self.client.login(username="admin", password="admin")

        response = self.client.post(
            self.reverse_url('api-round-detail'),
            json.dumps({
                "break_category": None,
                "starts_at": None,
                "seq": 1,
                "completed": True,
                "name": "Round 1",
                "abbreviation": "R1",
                "stage": "P",
                "draw_type": "R",
                "draw_status": "R",
                "silent": True,
                "motions_released": False,
                "weight": 1,
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['silent'], True)
        self.round.refresh_from_db()
        self.assertEqual(self.round.silent, True)


class PairingViewsetTests(CompletedTournamentTestMixin, APITestCase):
    round_seq = 1

    def setUp(self):
        super().setUp()
        self.tournament.preferences['public_features__public_draw'] = 'all-released'
        debate = self.round.debate_set.first()
        debate.flags = ['max_swapped']
        debate.save()
        debate.debateteam_set.update(flags=['pullup'])

    def test_exclude_flags_public(self):
        response = self.client.get(self.reverse_url('api-pairing-list'))
        self.assertEqual(response.status_code, 200)
        for debate in response.data:
            self.assertNotIn('flags', debate)
            for team in debate['teams']:
                self.assertNotIn('flags', team)

    def test_include_flags_authenticated(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(self.reverse_url('api-pairing-list'))
        self.assertEqual(response.status_code, 200)
        flagged = [debate for debate in response.data if debate['flags']]
        self.assertEqual(len(flagged), 1)
        self.assertEqual([team['flags'] for team in flagged[0]['teams']], [['pullup'], ['pullup']])

    def test_generate_draw_returns_pairing_urls(self):
        self.client.login(username="admin", password="admin")
        self.round.draw_status = Round.Status.NONE
        self.round.save(update_fields=['draw_status'])
        for team in self.tournament.team_set.order_by('pk')[:4]:
            RoundAvailability.objects.create(round=self.round, content_object=team)

        response = self.client.post(self.reverse_url('api-generate-pairing'), {}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data)
        self.assertCountEqual(
            [pairing['url'] for pairing in response.data],
            ['http://testserver' + self.reverse_url('api-pairing-detail', debate_pk=pk)
             for pk in self.round.debate_set.values_list('pk', flat=True)],
        )


class GeneratePairingTests(CompletedTournamentTestMixin, APITestCase):
    fixtures = ['after_round_1.json']
    round_seq = 2

    def setUp(self):
        super().setUp()
        self.client.login(username="admin", password="admin")
        self.tournament.preferences['standings__team_standings_precedence'] = ['wins', 'speaks_sum']
        set_availability(self.tournament.team_set.all(), self.round)
        self.round.draw_type = Round.DrawType.RANDOM
        self.round.save(update_fields=['draw_type'])

    def test_overrides_random_round_with_power_pairing_and_bracket_penalty(self):
        response = self.client.post(self.reverse_url('api-generate-pairing'), {
            'draw_type': Round.DrawType.POWERPAIRED,
            'options': {
                'avoid_conflicts': 'graph_one',
                'odd_bracket': 'pullup_top',
                'bracket_penalty': 10,
            },
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.round.refresh_from_db()
        self.assertEqual(self.round.draw_type, Round.DrawType.POWERPAIRED)
        self.assertEqual(self.round.draw_status, Round.Status.DRAFT)
        self.assertEqual(len(response.data), self.round.debate_set.count())
        self.assertEqual(self.round.debate_set.count(), self.round.active_teams.count() // 2)

    def test_rejects_option_for_different_draw_format(self):
        response = self.client.post(self.reverse_url('api-generate-pairing'),
            {'draw_type': Round.DrawType.POWERPAIRED, 'options': {'position_cost': 'simple'}},
            format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn("position_cost", str(response.data))
        self.round.refresh_from_db()
        self.assertEqual(self.round.draw_type, Round.DrawType.RANDOM)
        self.assertEqual(self.round.draw_status, Round.Status.NONE)
        self.assertFalse(self.round.debate_set.exists())


class InstitutionViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        super().setUp()
        self.tournament.preferences['public_features__public_institutions_list'] = True
        institution = self.tournament.team_set.exclude(institution=None).first().institution
        tournament_institution = self.tournament.tournamentinstitution_set.create(institution=institution)
        tournament_institution.coach_set.create(name="Coach", email="coach@example.com",
            phone="0123456789", url_key="coachkey", gender='F', pronoun="she")

    def get_coaches(self):
        response = self.client.get(self.reverse_url('api-institution-list'))
        self.assertEqual(response.status_code, 200)
        return [coach for institution in response.data for coach in institution.get('coaches') or []]

    def test_exclude_coach_private_fields_public(self):
        coaches = self.get_coaches()
        self.assertEqual(len(coaches), 1)
        for field in ('email', 'phone', 'url_key', 'gender', 'pronoun', 'answers'):
            self.assertNotIn(field, coaches[0])
        self.assertEqual(coaches[0]['name'], "Coach")

    def test_include_coach_private_fields_authenticated(self):
        self.client.login(username="admin", password="admin")
        coaches = self.get_coaches()
        self.assertEqual(len(coaches), 1)
        self.assertEqual(coaches[0]['email'], "coach@example.com")
        self.assertEqual(coaches[0]['url_key'], "coachkey")

    def test_include_only_venue_constraints_for_current_tournament(self):
        self.client.login(username="admin", password="admin")
        institution = self.tournament.tournamentinstitution_set.get().institution
        category = self.tournament.venuecategory_set.create(name='Accessible')
        other_tournament = Tournament.objects.create(slug='other-tournament')
        other_category = other_tournament.venuecategory_set.create(name='Accessible elsewhere')
        institution.venue_constraints.create(category=category, priority=1)
        institution.venue_constraints.create(category=other_category, priority=2)

        response = self.client.get(self.reverse_url('api-institution-list'))

        self.assertEqual(response.status_code, 200)
        data = next(row for row in response.data if row['id'] == institution.pk)
        self.assertEqual(data['venue_constraints'], [{
            'category': 'http://testserver' + self.reverse_url('api-venuecategory-detail', pk=category.pk),
            'priority': 1,
        }])


class TeamViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        super().setUp()
        self.tournament.preferences['public_features__public_participants'] = True
        Speaker.objects.filter(team__tournament=self.tournament).update(email="speaker@example.com")

    def test_redaction_for_unprivileged_user(self):
        self.client.force_authenticate(get_user_model().objects.create_user('outsider'))
        response = self.client.get(self.reverse_url('api-team-list'))
        self.assertEqual(response.status_code, 200)
        speaker = response.data[0]['speakers'][0]
        for field in ('email', 'phone', 'url_key'):
            self.assertNotIn(field, speaker)

    def test_exclude_speaker_private_fields_public(self):
        response = self.client.get(self.reverse_url('api-team-list'))
        self.assertEqual(response.status_code, 200)
        for team in response.data:
            self.assertGreater(len(team['speakers']), 0)
            for speaker in team['speakers']:
                for field in ('email', 'phone', 'url_key', 'gender', 'pronoun', 'barcode', 'answers'):
                    self.assertNotIn(field, speaker)
                self.assertIn('name', speaker)

    def test_include_speaker_private_fields_authenticated(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(self.reverse_url('api-team-list'))
        self.assertEqual(response.status_code, 200)
        for team in response.data:
            self.assertGreater(len(team['speakers']), 0)
            for speaker in team['speakers']:
                self.assertEqual(speaker['email'], "speaker@example.com")
                self.assertIn('url_key', speaker)

    def test_create_with_speakers(self):
        self.client.login(username="admin", password="admin")
        response = self.client.post(self.reverse_url('api-team-list'), {
            'reference': "New team",
            'speakers': [{'name': "New speaker", 'email': "new@example.com"}],
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual([speaker['name'] for speaker in response.data['speakers']], ["New speaker"])
        self.assertEqual(Speaker.objects.get(email="new@example.com").team_id, response.data['id'])

    def test_update_with_speakers(self):
        self.client.login(username="admin", password="admin")
        team = self.tournament.team_set.first()
        speakers = team.speaker_set.count()
        response = self.client.patch(self.reverse_url('api-team-detail', pk=team.pk), {
            'speakers': [{'name': "New speaker", 'email': "new@example.com"}],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(team.speaker_set.count(), speakers + 1)

    def test_update_rejects_duplicate_team_reference(self):
        self.client.login(username="admin", password="admin")
        team = self.tournament.team_set.filter(institution__isnull=False).first()
        duplicate = self.tournament.team_set.create(institution=team.institution, reference="Duplicate")
        url = self.reverse_url('api-team-detail', pk=team.pk)

        for update in (self.client.patch, self.client.post):
            with self.subTest(method=update.__name__):
                response = update(url, {'reference': duplicate.reference})
                self.assertEqual(response.status_code, 400)
                self.assertIn('non_field_errors', response.data)
                self.assertEqual(Team.objects.get(pk=team.pk).reference, team.reference)

    def test_create_rejects_duplicate_blank_reference_of_unconfirmed_team(self):
        self.client.login(username="admin", password="admin")
        institution = self.tournament.team_set.filter(institution__isnull=False).first().institution
        self.tournament.team_set.create(
            institution=institution, registration_status=RegistrationStatus.UNCONFIRMED,
        )

        response = self.client.post(self.reverse_url('api-team-list'), {
            'institution': reverse('api-global-institution-detail', kwargs={'pk': institution.pk}),
        })

        self.assertEqual(response.status_code, 400)
        self.assertIn('non_field_errors', response.data)


class SpeakerCategoryViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        super().setUp()
        self.tournament.speakercategory_set.create(name='sc1', slug='sc1', seq=1, public=False)
        self.tournament.speakercategory_set.create(name='sc2', slug='sc2', seq=2, public=True)

    def test_private_excluded_public(self):
        response = self.client.get(reverse('api-speakercategory-list', kwargs={'tournament_slug': self.tournament.slug}))
        self.assertEqual(len(response.data), 1)

    def test_all_categories_authenticated(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(reverse('api-speakercategory-list', kwargs={'tournament_slug': self.tournament.slug}))
        self.assertEqual(len(response.data), 2)


class StandingsRoundTests(CompletedTournamentTestMixin, APITestCase):

    view_names = ('api-substantive-speaker-standings', 'api-reply-speaker-standings', 'api-team-standings')

    def setUp(self):
        super().setUp()
        self.client.login(username="admin", password="admin")

    def test_requires_explicit_round_when_no_prelims_completed(self):
        self.tournament.round_set.filter(stage=Round.Stage.PRELIMINARY).update(completed=False)

        for view_name in self.view_names:
            with self.subTest(view=view_name):
                response = self.client.get(self.reverse_url(view_name))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data, {'round': 'No completed preliminary rounds. Specify a round explicitly.'})

    def test_explicit_round_can_be_incomplete(self):
        self.tournament.round_set.update(completed=False)

        for view_name in self.view_names:
            with self.subTest(view=view_name):
                response = self.client.get(self.reverse_url(view_name), {'round': 2})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.data)

    def test_defaults_to_last_completed_preliminary_round(self):
        last_completed = self.tournament.round_set.filter(stage=Round.Stage.PRELIMINARY, completed=True).order_by('seq').last()

        for view_name in self.view_names:
            with self.subTest(view=view_name):
                url = self.reverse_url(view_name)
                response = self.client.get(url)
                explicit_response = self.client.get(url, {'round': last_completed.seq})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(explicit_response.status_code, 200)
                self.assertTrue(response.data)
                self.assertEqual(response.data, explicit_response.data)


class SpeakerRoundStandingsViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        super().setUp()
        self.client.login(username="admin", password="admin")

    def get_speeches(self, params=None):
        response = self.client.get(self.reverse_url('api-speaker-round-standings'), params or {})
        self.assertEqual(response.status_code, 200)
        return [
            speech
            for speaker in response.data
            for round_data in speaker['rounds']
            for speech in round_data['speeches']
        ]

    def test_paginates_before_loading_round_scores(self):
        url = self.reverse_url('api-speaker-round-standings')
        full_response = self.client.get(url)
        self.assertEqual(full_response.status_code, 200)
        self.assertGreater(len(full_response.data), 1)

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, {'limit': 1, 'offset': 1})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, full_response.data[1:2])
        self.assertIn('rel="next"', response['Link'])
        self.assertIn('rel="prev"', response['Link'])
        speaker_id = int(response.data[0]['speaker'].rsplit('/', 1)[1])
        score_queries = [q['sql'] for q in queries if 'FROM "results_speakerscore"' in q['sql']]
        self.assertEqual(len(score_queries), 1)
        self.assertIn('"results_speakerscore"."speaker_id" IN (%d)' % speaker_id, score_queries[0])
        self.assertNotIn('JOIN "participants_speaker"', score_queries[0])
        self.assertNotIn('JOIN "participants_person"', score_queries[0])

        response = self.client.get(url, {'limit': 1, 'offset': len(full_response.data)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    def test_defaults_to_substantive_speeches(self):
        self.assertTrue(SpeakerScore.objects.filter(position=self.tournament.reply_position).exists())

        speeches = self.get_speeches()

        self.assertTrue(speeches)
        self.assertTrue(all(speech['position'] <= self.tournament.last_substantive_position for speech in speeches))

    def test_can_filter_for_reply_speeches(self):
        speeches = self.get_speeches({'replies': 'true'})

        self.assertTrue(speeches)
        self.assertTrue(all(speech['position'] == self.tournament.reply_position for speech in speeches))

    def test_can_filter_for_ghost_speeches(self):
        SpeakerScore.objects.filter(ballot_submission__confirmed=True).update(ghost=True)

        speeches = self.get_speeches({'ghost': 'true', 'substantive': 'false'})

        self.assertTrue(speeches)
        self.assertTrue(all(speech['ghost'] for speech in speeches))

    def test_includes_scores_from_speakers_previous_team(self):
        score = SpeakerScore.objects.filter(
            ballot_submission__confirmed=True, position__lte=self.tournament.last_substantive_position,
        ).select_related(
            'speaker__team', 'debate_team__debate__round',
        ).first()
        speaker = score.speaker
        new_team = Team.objects.filter(tournament=self.tournament).exclude(pk=speaker.team_id).first()
        speaker.team = new_team
        speaker.save(update_fields=['team'])

        response = self.client.get(self.reverse_url('api-speaker-round-standings'))

        self.assertEqual(response.status_code, 200)
        speaker_data = next(item for item in response.data if item['speaker'].endswith('/%d' % speaker.pk))
        previous_round = next(
            item for item in speaker_data['rounds']
            if item['round'].endswith('/%d' % score.debate_team.debate.round.seq)
        )
        self.assertIn(score.score, [speech['score'] for speech in previous_round['speeches']])


class BreakEligibilityViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def test_get_eligible_teams(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(reverse('api-breakcategory-eligibility', kwargs={'tournament_slug': self.tournament.slug, 'pk': 1}))
        self.assertEqual(len(response.data), 2)


class SpeakerEligibilityViewsetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        super().setUp()
        self.sc = self.tournament.speakercategory_set.create(name='sc1', slug='sc1', seq=1, public=False)
        self.sc.speaker_set.set(self.tournament.team_set.first().speaker_set.all())

    def test_get_eligible_speakers(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(reverse('api-speakercategory-eligibility', kwargs={'tournament_slug': self.tournament.slug, 'pk': self.sc.pk}))
        self.assertEqual(len(response.data), 2)

    def test_unauthorized_if_private(self):
        response = self.client.get(reverse('api-speakercategory-eligibility', kwargs={'tournament_slug': self.tournament.slug, 'pk': self.sc.pk}))
        self.assertEqual(response.status_code, 401)


class BreakingTeamsViewsetTests(CompletedTournamentTestMixin, APITestCase):
    client_class = Client

    def test_get_breaking_teams(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(reverse('api-breakcategory-break', kwargs={'tournament_slug': self.tournament.slug, 'pk': 1}))
        self.assertEqual(len(response.data), 8)

    def test_generate_break(self):
        self.client.login(username="admin", password="admin")
        response = self.client.post(reverse('api-breakcategory-break', kwargs={'tournament_slug': self.tournament.slug, 'pk': 1}))
        self.assertEqual(len(response.data), 13)

    def test_delete_break(self):
        self.client.login(username="admin", password="admin")
        response = self.client.delete(reverse('api-breakcategory-break', kwargs={'tournament_slug': self.tournament.slug, 'pk': 1}))
        self.assertEqual(response.status_code, 204)

    def test_remove_breaking_team(self):
        self.client.login(username="admin", password="admin")
        response = self.client.patch(reverse('api-breakcategory-break', kwargs={'tournament_slug': self.tournament.slug, 'pk': 1}), {
            'team': 'http://testserver/api/v1/tournaments/demo/teams/7',
            'remark': 'w',
        }, content_type='application/json')
        self.assertEqual(len(response.data), 16)


class BallotViewSetTests(CompletedTournamentTestMixin, APITestCase):

    def get_ballot_url(self, ballot):
        return self.reverse_url('api-ballot-detail', round_seq=ballot.debate.round.seq, debate_pk=ballot.debate_id, pk=ballot.pk)

    def test_patch_discarded_preserves_confirmation(self):
        self.client.login(username="admin", password="admin")
        ballot = BallotSubmission.objects.filter(debate__round__tournament=self.tournament, confirmed=True).first()
        confirmation = (ballot.confirmer_id, ballot.confirm_timestamp)

        response = self.client.patch(self.get_ballot_url(ballot), {'discarded': True})

        self.assertEqual(response.status_code, 200)
        ballot.refresh_from_db()
        self.assertTrue(ballot.discarded)
        self.assertTrue(ballot.confirmed)
        self.assertEqual((ballot.confirmer_id, ballot.confirm_timestamp), confirmation)

    def test_delete_discards_and_logs_ballot(self):
        self.client.login(username="admin", password="admin")
        ballot = BallotSubmission.objects.filter(debate__round__tournament=self.tournament).first()

        response = self.client.delete(self.get_ballot_url(ballot))

        self.assertEqual(response.status_code, 200)
        ballot.refresh_from_db()
        self.assertTrue(ballot.discarded)
        log = ActionLogEntry.objects.get(type=ActionLogEntry.ActionType.BALLOT_DISCARD, agent=ActionLogEntry.Agent.API)
        self.assertEqual(log.content_object, ballot)

    def test_access_with_user_auth(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(reverse('api-ballot-list', kwargs={'tournament_slug': self.tournament.slug, 'round_seq': 1, 'debate_pk': 12}))
        self.assertEqual(response.status_code, 200)

    def test_access_with_private_url(self):
        self.tournament.preferences['data_entry__participant_ballots'] = 'private-urls'
        response = self.client.get(reverse('api-ballot-list', kwargs={'tournament_slug': self.tournament.slug, 'round_seq': 1, 'debate_pk': 12}), headers={"Authorization": "Key urlkey"})
        self.assertEqual(response.status_code, 200)

    def test_speaker_private_key_only_lists_ballots_for_their_team(self):
        self.tournament.preferences['data_entry__participant_ballots'] = 'private-urls'
        ballot = BallotSubmission.objects.get(debate_id=12, confirmed=True)
        speaker = ballot.debate.debateteam_set.first().team.speaker_set.first()
        speaker.url_key = 'speaker-ballot-test-key'
        speaker.save(update_fields=['url_key'])
        headers = {"Authorization": f"Key {speaker.url_key}"}
        other_ballot = BallotSubmission.objects.filter(
            debate__round=ballot.debate.round, confirmed=True,
        ).exclude(debate_id=ballot.debate_id).first()

        response = self.client.get(self.reverse_url('api-ballot-list', round_seq=1, debate_pk=ballot.debate_id), headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn(ballot.pk, [entry['id'] for entry in response.data])

        response = self.client.get(self.reverse_url('api-ballot-list', round_seq=1, debate_pk=other_ballot.debate_id), headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    def test_read_ballots_requires_explicit_release_or_private_url_access(self):
        url = self.reverse_url('api-ballot-list', round_seq=1, debate_pk=12)
        headers = {"Authorization": "Key urlkey"}
        self.tournament.preferences['data_entry__participant_ballots'] = 'off'
        self.tournament.preferences['tab_release__private_ballots_released'] = False
        self.tournament.preferences['tab_release__ballots_released'] = False
        self.tournament.preferences['tab_release__all_results_released'] = False
        self.assertEqual(self.client.get(url, headers=headers).status_code, 403)

        self.tournament.preferences['tab_release__private_ballots_released'] = True
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=headers).status_code, 200)

        self.tournament.preferences['tab_release__ballots_released'] = True
        self.assertEqual(self.client.get(url).status_code, 200)


class ParticipantCheckinTests(CompletedTournamentTestMixin, APITestCase):

    def test_participant_self_checkin_requires_enabled_private_key(self):
        adjudicator = Adjudicator.objects.create(tournament=self.tournament, name='Check-in adjudicator', url_key='checkin-test-key')
        PersonIdentifier.objects.create(person=adjudicator)
        url = self.reverse_url('api-adjudicator-checkin', pk=adjudicator.pk)
        headers = {"Authorization": f"Key {adjudicator.url_key}"}

        self.tournament.preferences['data_entry__public_checkins_submit'] = False
        self.assertEqual(self.client.get(url, headers=headers).status_code, 403)

        self.tournament.preferences['data_entry__public_checkins_submit'] = True
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=headers).status_code, 200)
        self.assertEqual(self.client.post(url, headers=headers).status_code, 403)


class RoundActionTests(CompletedTournamentTestMixin, APITestCase):
    round_seq = 1

    def setUp(self):
        super().setUp()
        self.client.login(username="admin", password="admin")

    def assert_round_action_logged(self, action_type):
        log = ActionLogEntry.objects.get(type=action_type, agent=ActionLogEntry.Agent.API)
        self.assertEqual(log.content_object, self.round)
        self.assertEqual(log.round, self.round)
        self.assertEqual(log.tournament, self.tournament)

    def test_delete_all_pairings(self):
        self.assertTrue(self.round.debate_set.exists())
        response = self.client.delete(self.reverse_url('api-pairing-list'))

        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.round.debate_set.exists())
        self.assert_round_action_logged(ActionLogEntry.ActionType.DRAW_REGENERATE)

    def test_delete_all_preformed_panels(self):
        PreformedPanel.objects.create(round=self.round, room_rank=1)
        response = self.client.delete(self.reverse_url('api-preformedpanel-list'))

        self.assertEqual(response.status_code, 204)
        self.assertFalse(PreformedPanel.objects.filter(round=self.round).exists())
        self.assert_round_action_logged(ActionLogEntry.ActionType.PREFORMED_PANELS_DELETE)

    def test_add_blank_preformed_panels(self):
        response = self.client.put(self.reverse_url('api-preformedpanel-list'))

        self.assertEqual(response.status_code, 200)
        expected_panels = self.tournament.team_set.count() // self.tournament.pref('teams_in_debate')
        self.assertGreater(expected_panels, 0)
        self.assertEqual(PreformedPanel.objects.filter(round=self.round).count(), expected_panels)
        self.assertEqual(len(response.data), expected_panels)
        self.assert_round_action_logged(ActionLogEntry.ActionType.PREFORMED_PANELS_CREATE)

    @patch('utils.channels.get_channel_layer')
    def test_debate_checkin_broadcasts_matchup(self, get_channel_layer):
        group_send = AsyncMock()
        get_channel_layer.return_value.group_send = group_send
        debate = self.round.debate_set.first()
        url = self.reverse_url('api-debate-checkin', debate_pk=debate.pk)
        response = self.client.post(url)
        self.assertEqual(response.status_code, 201)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.put(url)
            group_send.assert_not_awaited()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['checked'])
        self.assertIsNotNone(response.data['timestamp'])
        self.assertEqual(Event.objects.filter(identifier=debate.checkin_identifier).count(), 1)
        group_send.assert_awaited_once()
        message = group_send.call_args.args[1]
        self.assertTrue(message['created'])
        self.assertEqual(message['checkins'][0]['owner_name'], debate.matchup)


class AvailabilitiesViewSetTests(CompletedTournamentTestMixin, APITestCase):
    round_seq = 1

    def setUp(self):
        super().setUp()
        self.client.login(username="admin", password="admin")
        RoundAvailability.objects.filter(round=self.round).delete()
        self.objects = {
            'adjudicators': self.tournament.adjudicator_set.first(),
            'teams': self.tournament.team_set.first(),
            'venues': self.tournament.venue_set.first(),
        }
        for obj in self.objects.values():
            RoundAvailability.objects.create(round=self.round, content_object=obj)

    def get_availabilities(self, params=None):
        response = self.client.get(self.reverse_url('api-availability-list'), params or {})
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_no_types_returns_no_availabilities(self):
        self.assertEqual(self.get_availabilities(), [])

    def test_filters_availabilities_by_requested_type(self):
        for param, obj in self.objects.items():
            with self.subTest(param=param):
                availabilities = self.get_availabilities({param: 'true'})
                self.assertEqual(len(availabilities), 1)
                self.assertTrue(availabilities[0].endswith('/%d' % obj.pk))

    def test_can_request_multiple_availability_types(self):
        availabilities = self.get_availabilities({'teams': 'true', 'venues': 'true'})

        self.assertEqual(len(availabilities), 2)
        self.assertEqual(
            {int(url.rsplit('/', 1)[-1]) for url in availabilities},
            {self.objects['teams'].pk, self.objects['venues'].pk},
        )

    def test_marking_available_participants_is_idempotent(self):
        params = {param: 'true' for param in self.objects}
        expected = self.get_availabilities(params)
        url = self.reverse_url('api-availability-list') + '?' + '&'.join('%s=true' % param for param in params)

        for _ in range(2):
            response = self.client.put(url, expected)

            self.assertEqual(response.status_code, 200)
            self.assertCountEqual(response.data, expected)
            self.assertEqual(RoundAvailability.objects.filter(round=self.round).count(), len(expected))

    def test_marking_available_ignores_duplicates_and_adds_new_participants(self):
        params = {param: 'true' for param in self.objects}
        existing = self.get_availabilities(params)
        new_urls = []
        for obj in self.objects.values():
            participant = getattr(self.tournament, obj._meta.model_name + '_set').exclude(pk=obj.pk).first()
            self.assertIsNotNone(participant)
            new_urls.append('http://testserver' + reverse('api-%s-detail' % obj._meta.model_name, kwargs={
                'tournament_slug': self.tournament.slug, 'pk': participant.pk,
            }))
        url = self.reverse_url('api-availability-list') + '?' + '&'.join('%s=true' % param for param in params)

        response = self.client.put(url, existing + new_urls * 2)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.data, existing + new_urls)
        self.assertEqual(RoundAvailability.objects.filter(round=self.round).count(), len(existing) + len(new_urls))

    def test_write_methods_accept_items_from_tournament(self):
        for method in ('put', 'patch', 'post'):
            for obj in self.objects.values():
                with self.subTest(method=method, model=type(obj).__name__):
                    availability = obj.round_availabilities.filter(round=self.round)
                    availability.delete()
                    if method != 'put':
                        RoundAvailability.objects.create(round=self.round, content_object=obj)
                    url = reverse('api-%s-detail' % obj._meta.model_name, kwargs={
                        'tournament_slug': self.tournament.slug, 'pk': obj.pk,
                    })

                    response = getattr(self.client, method)(
                        self.reverse_url('api-availability-list'), [url], format='json')

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(availability.exists(), method == 'put')

    def test_write_methods_reject_items_from_other_tournament(self):
        other_tournament = Tournament.objects.create(slug='other')
        other_objects = [
            Adjudicator.objects.create(tournament=other_tournament, name='Other adjudicator'),
            Team.objects.create(tournament=other_tournament, reference='Other team'),
            Venue.objects.create(tournament=other_tournament, name='Other room', priority=0),
        ]
        for method in ('put', 'patch', 'post'):
            for obj in other_objects:
                for slug in (other_tournament.slug, self.tournament.slug):
                    with self.subTest(method=method, model=type(obj).__name__, slug=slug):
                        local_obj = self.objects['teams']
                        if method == 'put':
                            local_obj.round_availabilities.filter(round=self.round).delete()
                        elif not local_obj.round_availabilities.filter(round=self.round).exists():
                            RoundAvailability.objects.create(round=self.round, content_object=local_obj)
                        local_url = reverse('api-team-detail', kwargs={
                            'tournament_slug': self.tournament.slug, 'pk': local_obj.pk,
                        })
                        foreign_url = reverse('api-%s-detail' % obj._meta.model_name, kwargs={
                            'tournament_slug': slug, 'pk': obj.pk,
                        })
                        before = set(RoundAvailability.objects.values_list('pk', flat=True))

                        response = getattr(self.client, method)(
                            self.reverse_url('api-availability-list'),
                            [local_url, foreign_url], format='json')

                        self.assertEqual(response.status_code, 400)
                        self.assertEqual(set(RoundAvailability.objects.values_list('pk', flat=True)), before)


class SideAllocationsViewTests(CompletedTournamentTestMixin, APITestCase):
    round_seq = 4

    def setUp(self):
        super().setUp()
        self.client.login(username="admin", password="admin")
        self.tournament.preferences['public_features__public_side_allocations'] = False
        self.teams = list(self.tournament.team_set.order_by('id')[:4])
        self.url = self.reverse_url('api-sideallocation-list')

    def team_url(self, team):
        return 'http://testserver' + reverse_tournament('api-team-detail', self.tournament, kwargs={'pk': team.pk})

    def allocate(self, team, side, round=None):
        TeamSideAllocation.objects.create(round=round or self.round, team=team, side=side)

    def get_allocations(self):
        return dict(TeamSideAllocation.objects.filter(round=self.round).values_list('team_id', 'side'))

    def test_get_side_allocations(self):
        self.allocate(self.teams[1], 1)
        self.allocate(self.teams[0], 0)
        self.allocate(self.teams[2], 1, round=self.tournament.round_set.get(seq=3))

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [
            {'team': self.team_url(self.teams[0]), 'side': 'aff'},
            {'team': self.team_url(self.teams[1]), 'side': 'neg'},
        ])

    def test_put_replaces_side_allocations(self):
        self.allocate(self.teams[0], 0)
        self.allocate(self.teams[1], 0)

        response = self.client.put(self.url, [
            {'team': self.team_url(self.teams[1]), 'side': 'neg'},
            {'team': self.team_url(self.teams[2]), 'side': 0},
            {'team': self.team_url(self.teams[3]), 'side': None},
        ], format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [
            {'team': self.team_url(self.teams[1]), 'side': 'neg'},
            {'team': self.team_url(self.teams[2]), 'side': 'aff'},
        ])
        self.assertEqual(self.get_allocations(), {self.teams[1].id: 1, self.teams[2].id: 0})

    def test_patch_updates_included_teams(self):
        self.allocate(self.teams[0], 0)
        self.allocate(self.teams[1], 1)
        self.allocate(self.teams[2], 1)

        response = self.client.patch(self.url, [
            {'team': self.team_url(self.teams[0]), 'side': 'neg'},
            {'team': self.team_url(self.teams[1]), 'side': None},
            {'team': self.team_url(self.teams[3]), 'side': 'aff'},
        ], format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.get_allocations(), {self.teams[0].id: 1, self.teams[2].id: 1, self.teams[3].id: 0})
        self.assertEqual(len(response.json()), 3)

    def test_delete_side_allocations(self):
        other_round = self.tournament.round_set.get(seq=3)
        self.allocate(self.teams[0], 0)
        self.allocate(self.teams[1], 1)
        self.allocate(self.teams[0], 1, round=other_round)

        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.get_allocations(), {})
        self.assertTrue(TeamSideAllocation.objects.filter(round=other_round).exists())

    def test_logs_action(self):
        response = self.client.patch(self.url, [{'team': self.team_url(self.teams[0]), 'side': 'aff'}], format='json')
        self.assertEqual(response.status_code, 200)
        log = ActionLogEntry.objects.get(type=ActionLogEntry.ActionType.SIDE_PREALLOCATIONS_SAVE)
        self.assertEqual(log.agent, ActionLogEntry.Agent.API)
        self.assertEqual(log.round, self.round)

    def test_rejects_invalid_allocations(self):
        other_tournament = Tournament.objects.create(slug='other', name='Other')
        other_team = other_tournament.team_set.create(reference='Other')
        other_team_url = 'http://testserver' + reverse_tournament('api-team-detail', other_tournament, kwargs={'pk': other_team.pk})
        self.allocate(self.teams[0], 0)

        payloads = {
            'duplicate team': [
                {'team': self.team_url(self.teams[1]), 'side': 'aff'},
                {'team': self.team_url(self.teams[1]), 'side': 'neg'},
            ],
            'side not in format': [{'team': self.team_url(self.teams[1]), 'side': 'co'}],
            'bye': [{'team': self.team_url(self.teams[1]), 'side': 'bye'}],
            'side out of range': [{'team': self.team_url(self.teams[1]), 'side': 2}],
            'missing side': [{'team': self.team_url(self.teams[1])}],
            'team in other tournament': [{'team': other_team_url, 'side': 'aff'}],
            'not a list': {'team': self.team_url(self.teams[1]), 'side': 'aff'},
        }
        for method in ['put', 'patch']:
            for name, payload in payloads.items():
                with self.subTest(method=method, payload=name):
                    response = getattr(self.client, method)(self.url, payload, format='json')
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(self.get_allocations(), {self.teams[0].id: 0})

    def test_public_access(self):
        self.client.logout()
        self.allocate(self.teams[0], 0)
        payload = [{'team': self.team_url(self.teams[1]), 'side': 'aff'}]

        self.assertEqual(self.client.get(self.url).status_code, 401)

        self.tournament.preferences['public_features__public_side_allocations'] = True
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [{'team': self.team_url(self.teams[0]), 'side': 'aff'}])

        for method in ['put', 'patch', 'delete']:
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.url, payload, format='json')
                self.assertEqual(response.status_code, 401)
        self.assertEqual(self.get_allocations(), {self.teams[0].id: 0})

    def test_requires_permission(self):
        user = get_user_model().objects.create_user(username='sides', password='sides')
        self.client.force_authenticate(user=user)
        payload = [{'team': self.team_url(self.teams[0]), 'side': 'aff'}]

        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.patch(self.url, payload, format='json').status_code, 403)
        self.assertEqual(self.get_allocations(), {})

        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.EDIT_ALLOCATESIDES)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.patch(self.url, payload, format='json').status_code, 200)
        self.assertEqual(self.get_allocations(), {self.teams[0].id: 0})


class ActionLogEntryViewSetTests(CompletedTournamentTestMixin, APITestCase):

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.get(username="admin")
        self.client.login(username="admin", password="admin")

    def log(self, content_object=None, type=ActionLogEntry.ActionType.TOURNAMENT_EDIT, **kwargs):
        kwargs.setdefault('tournament', self.tournament)
        return ActionLogEntry.objects.log(type=type, user=self.user, content_object=content_object, **kwargs)

    def get_entries(self, params=None):
        response = self.client.get(self.reverse_url('api-actionlogentry-list'), params or {})
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_list_entries(self):
        round = self.tournament.round_set.get(seq=2)
        first = self.log(round, ActionLogEntry.ActionType.DRAW_CREATE, round=round, agent=ActionLogEntry.Agent.API)
        second = self.log(ip_address='127.0.0.1')

        entries = self.get_entries()

        self.assertEqual([entry['id'] for entry in entries], [first.id, second.id])
        tournament_url = V1_ROOT_URL + "/tournaments/" + self.tournament.slug
        self.assertEqual(entries[0], {
            'id': first.id,
            'url': tournament_url + "/action-log/%d" % first.id,
            'type': 'dr.crea',
            'timestamp': DateTimeField().to_representation(first.timestamp),
            'user': self.user.id,
            'ip_address': None,
            'agent': 'a',
            'round': tournament_url + "/rounds/2",
            'object': tournament_url + "/rounds/2",
            'content_type': 'tournaments.round',
            'object_id': round.pk,
            'object_repr': round.name,
            'change_data': None,
        })
        self.assertIsNone(entries[1]['round'])
        self.assertIsNone(entries[1]['object'])
        self.assertEqual(entries[1]['ip_address'], '127.0.0.1')

    def test_filters_and_tournament_scope(self):
        round = self.tournament.round_set.get(seq=2)
        first = self.log(round, ActionLogEntry.ActionType.DRAW_CREATE, round=round, agent=ActionLogEntry.Agent.API)
        second = self.log(self.tournament, agent=ActionLogEntry.Agent.API)
        other = get_user_model().objects.create_user('other-logger')
        third = ActionLogEntry.objects.log(tournament=self.tournament, type=ActionLogEntry.ActionType.TOURNAMENT_EDIT, user=other)
        self.log(tournament=Tournament.objects.create(slug='another', name='Another'), agent=ActionLogEntry.Agent.API)

        for params, expected in [
            ({'type': 'dr.crea'}, [first]),
            ({'agent': 'a'}, [first, second]),
            ({'user': self.user.pk}, [first, second]),
            ({'round': round.seq}, [first]),
            ({'content_type': 'tournaments.round'}, [first]),
            ({'agent': 'a', 'type': third.type}, [second]),
            ({'user': other.pk, 'agent': 'a'}, []),
        ]:
            with self.subTest(params=params):
                self.assertEqual([item['id'] for item in self.get_entries(params)], [entry.pk for entry in expected])

    def test_half_open_time_range(self):
        first, second, third = [self.log() for _ in range(3)]
        for day, entry in enumerate((first, second, third), start=1):
            ActionLogEntry.objects.filter(pk=entry.pk).update(timestamp=f'2026-01-0{day}T00:00:00Z')
        entries = self.get_entries({'since': '2026-01-02T01:00:00+01:00', 'until': '2026-01-03T00:00:00Z'})
        self.assertEqual([entry['id'] for entry in entries], [second.pk])

    def test_ordering_and_filtered_pagination(self):
        first, second = [self.log(agent=ActionLogEntry.Agent.API) for _ in range(2)]
        ActionLogEntry.objects.filter(pk=second.pk).update(timestamp=first.timestamp)
        self.log()
        last = self.log(agent=ActionLogEntry.Agent.API)
        self.assertEqual([row['id'] for row in self.get_entries({'agent': 'a'})], [first.pk, second.pk, last.pk])
        url = self.reverse_url('api-actionlogentry-list')
        response = self.client.get(url, {'ordering': '-timestamp', 'agent': 'a', 'limit': 2})
        self.assertEqual([row['id'] for row in response.data], [last.pk, second.pk])
        next_link = response.headers['Link'].split('>; rel="next"')[0].removeprefix('<')
        self.assertEqual(parse_qs(urlsplit(next_link).query), {
            'agent': ['a'], 'ordering': ['-timestamp'], 'limit': ['2'], 'offset': ['2'],
        })
        page = self.client.get(next_link)
        self.assertEqual([row['id'] for row in page.data], [first.pk])
        self.assertIn('rel="prev"', page.headers['Link'])
        self.assertNotIn('rel="next"', page.headers['Link'])

    def test_invalid_list_filters(self):
        url = self.reverse_url('api-actionlogentry-list')
        for params in [
            {'type': 'unknown'}, {'agent': 'invalid'}, {'user': -1}, {'round': 999},
            {'content_type': 'venue'}, {'ordering': 'user'}, {'since': 'yesterday'},
            {'since': '2026-01-02T00:00:00Z', 'until': '2026-01-01T00:00:00Z'},
        ]:
            with self.subTest(params=params):
                self.assertEqual(self.client.get(url, params).status_code, 400)

    def test_list_filters_do_not_affect_detail(self):
        entry = self.log()
        url = self.reverse_url('api-actionlogentry-detail', pk=entry.pk)
        self.assertEqual(self.client.get(url, {'agent': 'a'}).status_code, 200)

    def test_get_entry_detail(self):
        entry = self.log(self.tournament)
        response = self.client.get(self.reverse_url('api-actionlogentry-detail', pk=entry.pk))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['id'], entry.id)
        self.assertEqual(response.data['object'], V1_ROOT_URL + "/tournaments/" + self.tournament.slug)

    def test_object_urls_link_to_endpoints(self):
        round = self.tournament.round_set.get(seq=1)
        debate = round.debate_set.first()
        ballot = debate.ballotsubmission_set.first()
        panel = PreformedPanel.objects.create(round=round, room_rank=1)
        self.tournament.preferences['ui_options__team_code_names'] = 'off'  # Store the preference in the database
        preference = TournamentPreferenceModel.objects.get(instance=self.tournament, section='ui_options', name='team_code_names')
        adjudicator = self.tournament.adjudicator_set.first()
        feedback = AdjudicatorFeedback.objects.create(adjudicator=adjudicator, source_team=debate.debateteam_set.first(), score=3)
        question = AdjudicatorFeedbackQuestion.objects.filter(tournament=self.tournament).first()
        team = self.tournament.team_set.first()
        speaker = team.speaker_set.first()
        motion = self.tournament.motion_set.first()
        venue = self.tournament.venue_set.first()
        break_category = self.tournament.breakcategory_set.first()
        institution = Institution.objects.first()

        tournament_path = "/tournaments/" + self.tournament.slug
        debate_path = tournament_path + "/rounds/1/pairings/%d" % debate.pk
        objects = [
            (self.tournament, tournament_path),
            (round, tournament_path + "/rounds/1"),
            (debate, debate_path),
            (ballot, debate_path + "/ballots/%d" % ballot.pk),
            (panel, tournament_path + "/rounds/1/preformed-panels/%d" % panel.pk),
            (preference, tournament_path + "/preferences/ui_options__team_code_names"),
            (adjudicator, tournament_path + "/adjudicators/%d" % adjudicator.pk),
            (adjudicator.adjudicatorbasescorehistory_set.first(), tournament_path + "/adjudicators/%d" % adjudicator.pk),
            (feedback, tournament_path + "/feedback/%d" % feedback.pk),
            (question, tournament_path + "/feedback-questions/%d" % question.pk),
            (team, tournament_path + "/teams/%d" % team.pk),
            (speaker, tournament_path + "/speakers/%d" % speaker.pk),
            (motion, tournament_path + "/motions/%d" % motion.pk),
            (venue, tournament_path + "/venues/%d" % venue.pk),
            (break_category, tournament_path + "/break-categories/%d" % break_category.pk),
            (institution, "/institutions/%d" % institution.pk),
            (TournamentInstitution.objects.create(tournament=self.tournament, institution=institution),
                "/institutions/%d" % institution.pk),
        ]

        for obj, path in objects:
            with self.subTest(model=type(obj).__name__):
                entry = self.log(obj)
                response = self.client.get(self.reverse_url('api-actionlogentry-detail', pk=entry.pk))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data['object'], V1_ROOT_URL + path)
                self.assertEqual(self.client.get(response.data['object']).status_code, 200)

    def test_object_null_if_deleted_or_without_endpoint(self):
        speaker = Speaker.objects.filter(team__tournament=self.tournament).first()
        speaker_id, name = speaker.pk, str(speaker)
        deleted_entry = self.log(speaker, ActionLogEntry.ActionType.SPEAKER_DELETE)
        speaker.delete()
        breaking_team = BreakingTeam.objects.filter(break_category__tournament=self.tournament).first()
        self.log(breaking_team, ActionLogEntry.ActionType.BREAK_EDIT_REMARKS)

        entries = self.get_entries()

        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['id'], deleted_entry.id)
        self.assertEqual(entries[0]['content_type'], 'participants.speaker')
        self.assertEqual(entries[0]['object_id'], speaker_id)
        self.assertEqual(entries[0]['object_repr'], name)
        self.assertEqual([entry['object'] for entry in entries], [None, None])

    def test_excludes_entries_of_other_tournaments(self):
        other = Tournament.objects.create(slug='other', name='Other')
        own_entry = self.log(self.tournament)
        other_entry = self.log(other, tournament=other)
        self.log(tournament=None)

        self.assertEqual([entry['id'] for entry in self.get_entries()], [own_entry.id])
        response = self.client.get(self.reverse_url('api-actionlogentry-detail', pk=other_entry.pk))
        self.assertEqual(response.status_code, 404)

    def test_constant_queries_for_objects(self):
        def count_list_queries():
            with CaptureQueriesContext(connection) as queries:
                self.get_entries()
            return len(queries)

        round = self.tournament.round_set.get(seq=1)
        for debate in round.debate_set.all()[:2]:
            self.log(debate, ActionLogEntry.ActionType.DEBATE_EDIT, round=round)
            self.log(debate.ballotsubmission_set.first(), ActionLogEntry.ActionType.BALLOT_CONFIRM, round=round)
        self.get_entries()  # Populate the content type cache
        expected_queries = count_list_queries()

        for debate in round.debate_set.all()[2:]:
            self.log(debate, ActionLogEntry.ActionType.DEBATE_EDIT, round=round)
            self.log(debate.ballotsubmission_set.first(), ActionLogEntry.ActionType.BALLOT_CONFIRM, round=round)
        self.assertEqual(count_list_queries(), expected_queries)

    def test_read_only(self):
        entry = self.log()
        list_url = self.reverse_url('api-actionlogentry-list')
        detail_url = self.reverse_url('api-actionlogentry-detail', pk=entry.pk)

        self.assertEqual(self.client.post(list_url, {'type': 'to.edit'}).status_code, 405)
        self.assertEqual(self.client.patch(detail_url, {'type': 'to.edit'}).status_code, 405)
        self.assertEqual(self.client.delete(detail_url).status_code, 405)
        self.assertTrue(ActionLogEntry.objects.filter(pk=entry.pk).exists())

    def test_unauthenticated(self):
        entry = self.log()
        self.client.logout()
        self.assertEqual(self.client.get(self.reverse_url('api-actionlogentry-list')).status_code, 401)
        self.assertEqual(self.client.get(self.reverse_url('api-actionlogentry-detail', pk=entry.pk)).status_code, 401)

    def test_requires_view_permission(self):
        entry = self.log()
        user = get_user_model().objects.create_user('log-viewer', password='log-viewer')
        self.client.login(username='log-viewer', password='log-viewer')
        self.assertEqual(self.get_entries(), [])
        self.assertEqual(self.client.get(self.reverse_url('api-actionlogentry-detail', pk=entry.pk)).status_code, 404)

        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.VIEW_SETTINGS)
        self.assertEqual([listed['id'] for listed in self.get_entries()], [entry.id])
        response = self.client.get(self.reverse_url('api-actionlogentry-detail', pk=entry.pk))
        self.assertEqual(response.status_code, 200)

    def test_ip_address_only_shown_to_staff(self):
        entry = self.log(ip_address='127.0.0.1')
        detail_url = self.reverse_url('api-actionlogentry-detail', pk=entry.pk)
        self.assertEqual(self.get_entries()[0]['ip_address'], '127.0.0.1')
        self.assertEqual(self.client.get(detail_url).data['ip_address'], '127.0.0.1')

        user = get_user_model().objects.create_user('log-viewer', password='log-viewer')
        UserPermission.objects.create(user=user, tournament=self.tournament, permission=Permission.VIEW_SETTINGS)
        self.client.login(username='log-viewer', password='log-viewer')
        self.assertNotIn('ip_address', self.get_entries()[0])
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('ip_address', response.data)
