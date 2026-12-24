from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import connection, connections
from django.urls import reverse
from rest_framework.serializers import ModelSerializer
from rest_framework.test import APIClient, APIRequestFactory, APITestCase, APITransactionTestCase

from actionlog.models import ActionLogEntry
from participants.models import Adjudicator, Institution, Team
from tournaments.models import Tournament
from utils.misc import reverse_tournament
from venues.models import VenueCategory

from ..serializers import AdjudicatorSerializer, PerTournamentInstitutionSerializer, TeamSerializer

User = get_user_model()


class RelationshipUpdateTests(APITestCase):
    def setUp(self):
        self.client.force_authenticate(User.objects.create_superuser(username='admin', password='admin'))
        self.tournament = Tournament.objects.create(slug='conflicts')
        self.team = Team.objects.create(tournament=self.tournament, reference='Team')
        self.adjudicator = Adjudicator.objects.create(tournament=self.tournament, name='Judge')
        self.institutions = [Institution.objects.create(name=name, code=name) for name in ['Old', 'Keep', 'New']]
        teams = [Team.objects.create(tournament=self.tournament, reference=name) for name in ['Old', 'Keep', 'New']]
        adjudicators = [Adjudicator.objects.create(tournament=self.tournament, name=name) for name in ['Old', 'Keep', 'New']]
        self.cases = [
            (self.team, 'api-team-detail', 'institution_conflicts', self.institutions, 'api-global-institution-detail'),
            (self.adjudicator, 'api-adjudicator-detail', 'institution_conflicts', self.institutions, 'api-global-institution-detail'),
            (self.adjudicator, 'api-adjudicator-detail', 'team_conflicts', teams, 'api-team-detail'),
            (self.adjudicator, 'api-adjudicator-detail', 'adjudicator_conflicts', adjudicators, 'api-adjudicator-detail'),
        ]
        self.categories = [VenueCategory.objects.create(tournament=self.tournament, name=name) for name in ['Old', 'Keep', 'New']]
        self.venue_cases = [(self.team, 'api-team-detail'), (self.adjudicator, 'api-adjudicator-detail'), (self.institutions[0], 'api-global-institution-detail')]

    def link(self, endpoint, obj):
        if endpoint == 'api-global-institution-detail':
            return reverse(endpoint, kwargs={'pk': obj.pk})
        return reverse_tournament(endpoint, self.tournament, kwargs={'pk': obj.pk})

    def assert_conflicts(self, response, participant, name, expected, status=200):
        self.assertEqual(response.status_code, status, response.data)
        if status == 200:
            self.assertNotIn('remove_' + name, response.data)
        participant.refresh_from_db()
        self.assertEqual(set(getattr(participant, name).all()), expected)

    def test_institution_changes_preserve_existing_conflicts(self):
        old, unrelated, new = self.institutions
        for participant, endpoint, name, objects, related_endpoint in self.cases[:2]:
            fields = {'reference': 'Team'} if isinstance(participant, Team) else {'name': 'Judge', 'team_conflicts': [], 'adjudicator_conflicts': []}
            for method, institution, conflicts in [
                ('patch', new, None), ('patch', None, []), ('patch', new, [new]), ('post', new, [new]),
            ]:
                with self.subTest(model=type(participant).__name__, method=method, institution=institution, conflicts=conflicts):
                    participant.institution = old
                    participant.save()
                    participant.institution_conflicts.set([old, unrelated])
                    data = dict(fields, institution=self.link(related_endpoint, institution) if institution else None)
                    if conflicts is not None:
                        data[name] = [self.link(related_endpoint, obj) for obj in conflicts]
                    expected = {old, unrelated, *(conflicts or [])} if method == 'patch' else set(conflicts)
                    response = getattr(self.client, method)(self.link(endpoint, participant), data)
                    self.assert_conflicts(response, participant, name, expected)
                    self.assertEqual(participant.institution, institution)

    def test_conflict_removal_only_logs_changed_membership_once(self):
        old, keep = self.institutions[:2]
        self.team.institution_conflicts.set([old, keep])
        url = self.link('api-team-detail', self.team)
        data = {'remove_institution_conflicts': [self.link('api-global-institution-detail', old)]}
        for _ in range(2):
            self.assertEqual(self.client.patch(url, data).status_code, 200)
        entry = ActionLogEntry.objects.get(tournament=self.tournament, type=ActionLogEntry.ActionType.TEAM_EDIT)
        self.assertEqual(entry.change_data, {'version': 1, 'changed_fields': ['institution_conflicts']})

    def test_explicit_add_remove_and_retries(self):
        for participant, endpoint, name, objects, related_endpoint in self.cases:
            with self.subTest(model=type(participant).__name__, field=name):
                old, keep, new = objects
                relation = getattr(participant, name)
                relation.set([old, keep])
                data = {name: [self.link(related_endpoint, new)], 'remove_' + name: [self.link(related_endpoint, old)]}
                for payload in [data, data, {'remove_' + name: []}]:
                    self.assert_conflicts(self.client.patch(self.link(endpoint, participant), payload), participant, name, {keep, new})

    def test_removal_without_additions_and_invalid_requests(self):
        for participant, endpoint, name, objects, related_endpoint in self.cases:
            with self.subTest(model=type(participant).__name__, field=name):
                old, keep, new = objects
                relation = getattr(participant, name)
                relation.set([old, keep])
                old_url = self.link(related_endpoint, old)
                url = self.link(endpoint, participant)
                response = self.client.patch(url, {name: [old_url], 'remove_' + name: [old_url]})
                self.assert_conflicts(response, participant, name, {old, keep}, status=400)
                missing_url = old_url.rsplit('/', 1)[0] + '/999999999'
                response = self.client.patch(url, {name: [self.link(related_endpoint, new)], 'remove_' + name: [missing_url]})
                self.assert_conflicts(response, participant, name, {old, keep}, status=400)
                response = self.client.patch(url, {'remove_' + name: [old_url, self.link(related_endpoint, new)]})
                self.assert_conflicts(response, participant, name, {keep})

    def test_reject_removal_on_post(self):
        for name in ['remove_institution_conflicts', 'remove_venue_constraints']:
            for url in [self.link('api-team-detail', self.team), reverse_tournament('api-team-list', self.tournament)]:
                response = self.client.post(url, {'reference': 'Created', name: []})
                self.assertEqual(response.status_code, 400)
                self.assertIn(name, response.data)
                self.assertFalse(Team.objects.filter(reference='Created').exists())

    def test_cross_tournament_and_unauthorized_removal(self):
        other = Tournament.objects.create(slug='other')
        team = Team.objects.create(tournament=other, reference='Other')
        url = self.link('api-adjudicator-detail', self.adjudicator)
        response = self.client.patch(url, {'remove_team_conflicts': [reverse_tournament('api-team-detail', other, kwargs={'pk': team.pk})]})
        self.assertEqual(response.status_code, 400)
        self.adjudicator.team_conflicts.add(self.team)
        self.client.force_authenticate(user=None)
        response = self.client.patch(url, {'remove_team_conflicts': [self.link('api-team-detail', self.team)]})
        self.assertIn(response.status_code, [401, 403])
        self.assertTrue(self.adjudicator.team_conflicts.filter(pk=self.team.pk).exists())

    def test_conflict_changes_roll_back_if_participant_save_fails(self):
        old, keep, new = self.institutions
        self.team.institution_conflicts.set([old, keep])
        data = {
            'institution_conflicts': [self.link('api-global-institution-detail', new)],
            'remove_institution_conflicts': [self.link('api-global-institution-detail', old)],
        }
        with patch.object(Team, 'save', side_effect=RuntimeError('save failed')), self.assertLogs('api.exceptions', level='ERROR'):
            response = self.client.patch(self.link('api-team-detail', self.team), data)
        self.assert_conflicts(response, self.team, 'institution_conflicts', {old, keep}, status=500)

    def test_schema_documents_write_only_removal_lists(self):
        response = self.client.get(reverse('api-schema'), HTTP_ACCEPT='application/vnd.oai.openapi+json')
        self.assertEqual(response.status_code, 200)
        schema = response.json()

        def properties(content):
            ref = content['application/json']['schema']['$ref']
            return schema['components']['schemas'][ref.rsplit('/', 1)[1]]['properties']

        for resource, conflicts, existing in [
            ('tournaments/{tournament_slug}/teams', ['institution_conflicts'], 'reference'),
            ('tournaments/{tournament_slug}/adjudicators', AdjudicatorSerializer.conflict_fields, 'base_score'),
            ('institutions', [], 'code'),
        ]:
            collection = '/api/v1/' + resource
            detail = schema['paths'][collection + '/{id}']
            patch = detail['patch']
            fields = properties(patch['requestBody']['content'])
            self.assertIn(existing, fields)
            removals = {'remove_' + name for name in conflicts} | {'remove_venue_constraints'}
            for name in conflicts:
                self.assertEqual(fields[name]['description'], 'Merges into existing conflicts.')
            for name in removals:
                self.assertEqual(fields[name]['type'], 'array')
                self.assertEqual(fields[name]['items']['format'], 'uri')
                self.assertTrue(fields[name]['writeOnly'])
                self.assertTrue(fields[name]['example'][0].startswith('https://example.com/api/v1/'))
                self.assertNotIn('Only available on PATCH', fields[name]['description'])
            for operation in [detail['post'], schema['paths'][collection]['post']]:
                self.assertTrue(removals.isdisjoint(properties(operation['requestBody']['content'])))
            self.assertTrue(removals.isdisjoint(properties(patch['responses']['200']['content'])))

    def test_venue_constraint_removal_and_retries(self):
        old, keep, new = self.categories
        for participant, endpoint in self.venue_cases:
            with self.subTest(model=type(participant).__name__):
                for category, priority in [(old, 1), (old, 2), (keep, 3)]:
                    participant.venue_constraints.create(category=category, priority=priority)
                url = self.link(endpoint, participant)
                removal = {'remove_venue_constraints': [self.link('api-venuecategory-detail', old)]}
                if isinstance(participant, Institution):
                    addition = {}
                    expected = {(keep.pk, 3)}
                else:
                    addition = {'venue_constraints': [{'category': self.link('api-venuecategory-detail', new), 'priority': 4}]}
                    expected = {(keep.pk, 3), (new.pk, 4)}
                for payload in [dict(removal, **addition), removal, {'remove_venue_constraints': []}, {}]:
                    response = self.client.patch(url, payload)
                    self.assertEqual(response.status_code, 200, response.data)
                    self.assertNotIn('remove_venue_constraints', response.data)
                    self.assertEqual(set(participant.venue_constraints.values_list('category_id', 'priority')), expected)
        self.assertEqual(old.venueconstraint_set.count(), 0)
        self.assertTrue(VenueCategory.objects.filter(pk=old.pk).exists())

    def test_venue_constraint_removal_validation(self):
        category = self.categories[0]
        foreign = VenueCategory.objects.create(tournament=Tournament.objects.create(slug='other'), name='Other')
        category_url = self.link('api-venuecategory-detail', category)
        foreign_url = reverse_tournament('api-venuecategory-detail', foreign.tournament, kwargs={'pk': foreign.pk})
        for participant, endpoint in self.venue_cases:
            participant.venue_constraints.create(category=category, priority=1)
            invalid = [[category_url.rsplit('/', 1)[0] + '/999999999']]
            if isinstance(participant, Institution):
                response = self.client.patch(self.link(endpoint, participant), {'remove_venue_constraints': [foreign_url]})
                self.assertEqual(response.status_code, 200, response.data)
            else:
                invalid.extend([[category_url], [foreign_url]])
            for removal in invalid:
                response = self.client.patch(self.link(endpoint, participant), {
                    'venue_constraints': [{'category': category_url, 'priority': 2}], 'remove_venue_constraints': removal,
                })
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(list(participant.venue_constraints.values_list('priority', flat=True)), [1])

    def test_venue_constraint_removal_rolls_back(self):
        category, _, new = self.categories
        other = self.institutions[1].venue_constraints.create(category=category, priority=1)
        for participant, endpoint in self.venue_cases:
            participant.venue_constraints.create(category=category, priority=1)
            with patch.object(type(participant), 'save', side_effect=RuntimeError('save failed')), self.assertLogs('api.exceptions', level='ERROR'):
                response = self.client.patch(self.link(endpoint, participant), {
                    'venue_constraints': [{'category': self.link('api-venuecategory-detail', new), 'priority': 2}],
                    'remove_venue_constraints': [self.link('api-venuecategory-detail', category)],
                })
            self.assertEqual(response.status_code, 500)
            self.assertEqual(list(participant.venue_constraints.values_list('category_id', 'priority')), [(category.pk, 1)])
            response = self.client.patch(self.link(endpoint, participant), {'remove_venue_constraints': [self.link('api-venuecategory-detail', category)]})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertTrue(type(other).objects.filter(pk=other.pk).exists())

    def test_venue_constraint_removal_permissions(self):
        context = {'request': APIRequestFactory().get('/'), 'tournament': self.tournament, 'view': None}
        context['request'].user = AnonymousUser()
        with patch('api.serializers.has_permission', return_value=False):
            for serializer in [TeamSerializer, AdjudicatorSerializer, PerTournamentInstitutionSerializer]:
                self.assertNotIn('remove_venue_constraints', serializer(context=context).fields)


class ConcurrentConflictTests(APITransactionTestCase):
    def test_concurrent_patch_additions_preserve_all_conflicts(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Requires separate PostgreSQL connections')
        user = User.objects.create_superuser(username='admin', password='admin')
        tournament = Tournament.objects.create(slug='concurrent-conflicts')
        source, existing, *targets = [
            Adjudicator.objects.create(tournament=tournament, name=f'Judge {i}') for i in range(7)
        ]
        source.adjudicator_conflicts.add(existing)
        url = reverse_tournament('api-adjudicator-detail', tournament, kwargs={'pk': source.pk})
        barrier, saves = Barrier(len(targets)), Lock()
        original_update = ModelSerializer.update

        def synchronized_update(serializer, instance, data):
            if isinstance(instance, Adjudicator) and instance.pk == source.pk:
                # Prepare every request before serializing saves, exposing stale-list replacement.
                barrier.wait(timeout=20)
                with saves:
                    return original_update(serializer, instance, data)
            return original_update(serializer, instance, data)

        def add_conflict(target):
            try:
                client = APIClient()
                client.force_authenticate(User.objects.get(pk=user.pk))
                target_url = reverse_tournament('api-adjudicator-detail', tournament, kwargs={'pk': target.pk})
                return client.patch(url, {'adjudicator_conflicts': [target_url]}, format='json').status_code
            finally:
                connections.close_all()

        with patch.object(ModelSerializer, 'update', synchronized_update), ThreadPoolExecutor(max_workers=len(targets)) as pool:
            self.assertEqual(list(pool.map(add_conflict, targets)), [200] * len(targets))
        expected = {existing.pk, *(target.pk for target in targets)}
        self.assertEqual(set(source.adjudicator_conflicts.values_list('pk', flat=True)), expected)
