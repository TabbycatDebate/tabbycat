from types import SimpleNamespace

from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase

from adjallocation.models import AdjudicatorInstitutionConflict, TeamInstitutionConflict
from participants.admin import AdjudicatorAdmin, AdjudicatorForm, TeamAdmin, TeamForm
from participants.models import Adjudicator, Institution, Speaker, Team
from tournaments.models import Tournament
from utils.tests import BaseMinimalTournamentTestCase


class SpeakerAdminTest(TestCase):
    def test_categories_must_match_the_submitted_team_tournament(self):
        tournament = Tournament.objects.create(slug='first')
        other_tournament = Tournament.objects.create(slug='second')
        team = tournament.team_set.create(reference='First team')
        other_team = other_tournament.team_set.create(reference='Second team')
        speaker = team.speaker_set.create(name='Speaker')
        category = tournament.speakercategory_set.create(name='Novice', slug='novice', seq=1)
        other_category = other_tournament.speakercategory_set.create(name='Novice', slug='novice', seq=1)
        speaker.categories.add(category)

        request = RequestFactory().post('/')
        request.user = AnonymousUser()
        form_class = admin.site.get_model_admin(Speaker).get_form(request, speaker)
        data = {'name': speaker.name, 'team': other_team.pk, 'categories': [category.pk]}
        form = form_class(data, instance=speaker)
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors.as_data()['categories'][0].code, 'invalid_speaker_category')

        form = form_class({**data, 'categories': [other_category.pk]}, instance=speaker)
        self.assertTrue(form.is_valid(), form.errors)
        saved_speaker = form.save()
        self.assertEqual(saved_speaker.team, other_team)
        self.assertQuerySetEqual(saved_speaker.categories.all(), [other_category])


class TestInstitutionConflictForms(BaseMinimalTournamentTestCase):
    def test_removal_checkbox_and_conflict_updates(self):
        for model, form_class, admin_class in [(Team, TeamForm, TeamAdmin), (Adjudicator, AdjudicatorForm, AdjudicatorAdmin)]:
            participant = model.objects.first()
            old = participant.institution
            new, unrelated = list(Institution.objects.exclude(pk=old.pk)[:2])
            form = form_class(instance=participant)
            self.assertTrue(form.fields['remove_previous_institution_conflict'].initial)
            field_names = admin_class(model, admin.site).get_fields(self._admin_request(), participant)
            self.assertEqual(field_names.index('remove_previous_institution_conflict'), field_names.index('institution') + 2)
            for target in [old, new, None]:
                for remove in [False, True]:
                    for create in [False, True]:
                        with self.subTest(model=model.__name__, target=target, remove=remove, create=create):
                            participant.institution = target
                            participant.save()
                            participant.institution_conflicts.set([old, unrelated])
                            form = SimpleNamespace(
                                instance=participant, initial={'institution': old.pk},
                                changed_data=['institution'] if target != old else [],
                                cleaned_data={'remove_previous_institution_conflict': remove, 'create_institution_conflict': create},
                                save_m2m=lambda: None,
                            )
                            model_admin = admin_class(model, admin.site)
                            model_admin.save_related(None, form, [], True)
                            expected = {old, unrelated}
                            if target != old:
                                if remove:
                                    expected.discard(old)
                                if create and target is not None:
                                    expected.add(target)
                            self.assertEqual(set(participant.institution_conflicts.all()), expected)
                            participant.institution_conflicts.add(old)
                            form.changed_data = []
                            model_admin.save_related(None, form, [], True)
                            self.assertEqual(set(participant.institution_conflicts.all()), expected | {old})

    def _admin_request(self):
        request = RequestFactory().get('/')
        request.user = AnonymousUser()
        return request

    def test_team_form_defaults_to_creating_institution_conflict_after_institution_field(self):
        form = TeamForm()

        self.assertTrue(form.fields['create_institution_conflict'].initial)
        self.assertEqual(
            list(form.fields).index('institution') + 1,
            list(form.fields).index('create_institution_conflict'),
        )
        admin_fields = TeamAdmin(Team, admin.site).get_fields(self._admin_request())
        self.assertEqual(
            admin_fields.index('institution') + 1,
            admin_fields.index('create_institution_conflict'),
        )

    def test_adjudicator_form_defaults_to_creating_institution_conflict_after_institution_field(self):
        form = AdjudicatorForm()

        self.assertTrue(form.fields['create_institution_conflict'].initial)
        self.assertEqual(
            list(form.fields).index('institution') + 1,
            list(form.fields).index('create_institution_conflict'),
        )
        admin_fields = AdjudicatorAdmin(Adjudicator, admin.site).get_fields(self._admin_request())
        self.assertEqual(
            admin_fields.index('institution') + 1,
            admin_fields.index('create_institution_conflict'),
        )

    def test_team_form_creates_institution_conflict_only_when_institution_changes(self):
        team = Team.objects.first()
        institutions = list(Institution.objects.exclude(pk=team.institution_id)[:2])
        data = {
            'reference': team.reference,
            'short_reference': team.short_reference,
            'code_name': team.code_name,
            'institution': team.institution_id,
            'create_institution_conflict': 'on',
            'tournament': team.tournament_id,
            'use_institution_prefix': team.use_institution_prefix,
            'institution_conflicts': [],
            'seed': team.seed or '',
            'type': team.type,
            'emoji': team.emoji or '',
            'registration_status': team.registration_status,
        }
        form = TeamForm(data=data, instance=team)
        form.fields['institution_conflicts'].required = False

        self.assertTrue(form.is_valid(), form.errors)
        form.save(commit=False).save()
        TeamAdmin(Team, admin.site).save_related(None, form, [], False)
        self.assertFalse(TeamInstitutionConflict.objects.exists())

        data['institution'] = institutions[0].pk
        form = TeamForm(data=data, instance=team)
        form.fields['institution_conflicts'].required = False

        self.assertTrue(form.is_valid(), form.errors)
        form.save(commit=False).save()
        TeamAdmin(Team, admin.site).save_related(None, form, [], False)
        self.assertTrue(TeamInstitutionConflict.objects.filter(
            team=team, institution=institutions[0],
        ).exists())

        TeamInstitutionConflict.objects.all().delete()
        data['institution'] = institutions[1].pk
        data.pop('create_institution_conflict')
        form = TeamForm(data=data, instance=team)
        form.fields['institution_conflicts'].required = False

        self.assertTrue(form.is_valid(), form.errors)
        form.save(commit=False).save()
        TeamAdmin(Team, admin.site).save_related(None, form, [], False)
        self.assertFalse(TeamInstitutionConflict.objects.exists())

    def test_adjudicator_form_creates_institution_conflict_when_institution_changes(self):
        adjudicator = Adjudicator.objects.first()
        form = AdjudicatorForm(data={
            'name': adjudicator.name,
            'last_name': adjudicator.last_name,
            'email': adjudicator.email,
            'phone': adjudicator.phone,
            'anonymous': adjudicator.anonymous,
            'code_name': adjudicator.code_name,
            'url_key': adjudicator.url_key,
            'gender': adjudicator.gender,
            'pronoun': adjudicator.pronoun,
            'institution': Institution.objects.exclude(pk=adjudicator.institution_id).first().pk,
            'create_institution_conflict': 'on',
            'tournament': adjudicator.tournament_id,
            'base_score': adjudicator.base_score,
            'institution_conflicts': [],
            'team_conflicts': [],
            'adjudicator_conflicts': [],
            'trainee': adjudicator.trainee,
            'breaking': adjudicator.breaking,
            'independent': adjudicator.independent,
            'adj_core': adjudicator.adj_core,
            'registration_status': adjudicator.registration_status,
        }, instance=adjudicator)
        for field_name in ('institution_conflicts', 'team_conflicts', 'adjudicator_conflicts'):
            form.fields[field_name].required = False

        self.assertTrue(form.is_valid(), form.errors)
        form.save(commit=False).save()
        AdjudicatorAdmin(Adjudicator, admin.site).save_related(None, form, [], False)
        self.assertTrue(AdjudicatorInstitutionConflict.objects.filter(
            adjudicator=adjudicator, institution=adjudicator.institution,
        ).exists())
