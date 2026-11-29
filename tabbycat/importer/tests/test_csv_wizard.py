from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, IntegrityError
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from importer.csv.base_types import DependencyPendingError
from importer.csv.forms import CSV_MAX_FILE_SIZE, CSV_MAX_FILES, CSV_MAX_ROWS, CSVPreviewFormSet, CSVTeamForm, CSVTypesForm, CSVUploadForm
from importer.csv.pipeline import CSVImportContext, process_csv_row
from importer.csv.references import ImportReferences
from importer.csv.row_forms import CSVSpeakerForm
from importer.csv.types import CSV_TYPES, guess_file_type, register_csv_type, SpeakerCSVType
from importer.models import CSVImportRun
from participants.models import Institution, Speaker, Team
from tournaments.models import Round, Tournament
from users.models import Group
from users.permissions import Permission
from utils.misc import reverse_tournament
from venues.models import Venue, VenueCategory


class CSVWizardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tournament = Tournament.objects.create(slug='csv-test')
        self.tournament.current_round = Round.objects.create(tournament=self.tournament, seq=1, name='Round 1', abbreviation='R1')
        self.tournament.save()
        self.institution = Institution.objects.create(name='Example University', code='EU')
        self.user = get_user_model().objects.create_superuser('csv-admin', 'admin@example.com', 'password')
        self.client.force_login(self.user)

    def upload(self, text='Team,Institution,Speaker 1 name,Speaker 1 email\nA,EU,Alice,alice@example.com\n'):
        response = self.client.post(reverse_tournament('importer-csv-upload', self.tournament), {
            'files': SimpleUploadedFile('teams.csv', text.encode()), 'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1,
        })
        self.assertEqual(response.status_code, 302)
        self.url = response.url
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.prefix = response.context['wizard']['management_form'].prefix
        return response

    def step(self, step, values):
        response = self.client.post(self.url, {f'{self.prefix}-current_step': step, **values})
        self.assertIn(response.status_code, (200, 302))
        return response

    def preview(self, text=None, speakers=1):
        self.upload(**({'text': text} if text is not None else {}))
        self.step('types', {'types-file_0': 'team'})
        response = self.step('mapping', {'mapping-column_0_0': 'reference', 'mapping-column_0_1': 'institution',
            'mapping-column_0_2': 'speaker_1_name' if speakers else '',
            'mapping-column_0_3': 'speaker_1_email' if speakers else ''})
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        return response

    def preview_data(self, rows):
        data = {'preview-TOTAL_FORMS': len(rows), 'preview-INITIAL_FORMS': len(rows),
            'preview-MIN_NUM_FORMS': 0, 'preview-MAX_NUM_FORMS': 1000}
        for i, row in enumerate(rows):
            data.update({f'preview-{i}-{key}': value for key, value in row.items()})
        return data

    def row(self, **changes):
        return {'reference': 'A', 'institution': self.institution.pk, 'use_institution_prefix': 'True', 'seed': '',
            'speaker_1_name': 'Alice', 'speaker_1_email': 'alice@example.com', **changes}

    def finish(self, rows):
        response = self.step('preview', self.preview_data(rows))
        self.assertEqual(response.context['wizard']['steps'].current, 'confirm', response.context['wizard']['form'].errors)
        self.assertFalse(Team.objects.exists())
        response = self.step('confirm', {'confirm-confirm': 'on'})
        self.assertEqual(response.status_code, 302)
        return response.url

    def test_wizard_creates_team_with_speaker_and_does_not_repeat(self):
        self.preview()
        url = self.finish([self.row()])
        run = CSVImportRun.objects.get()
        self.assertIsInstance(run.pk, int)
        self.assertEqual(url, reverse_tournament('importer-csv-results', self.tournament, kwargs={'run_id': run.pk}))
        self.assertRedirects(self.step('confirm', {'confirm-confirm': 'on'}), url)
        self.assertEqual(CSVImportRun.objects.count(), 1)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertFalse(Team.objects.exists())
        result = self.client.post(url, {'row': 0})
        self.assertEqual(result.json()['status'], 'imported', result.content)
        team = Team.objects.get()
        self.assertEqual(team.short_name, 'EU A')
        speaker = Speaker.objects.get()
        self.assertEqual(speaker.name, 'Alice')
        self.assertEqual(speaker.email, 'alice@example.com')
        self.assertTrue(speaker.url_key)
        self.assertTrue(speaker.code_name)
        self.assertTrue(team.teaminstitutionconflict_set.filter(institution=self.institution).exists())
        self.client.post(url, {'row': 0})
        self.assertEqual(Team.objects.count(), 1)
        self.assertEqual(Speaker.objects.count(), 1)
        self.assertEqual(self.client.get(url.replace('results/', 'errors/')).status_code, 200)

    def test_legacy_results_links_redirect_to_numerical_run(self):
        self.preview()
        url = self.finish([self.row()])
        legacy_results = self.url + 'results/'
        self.assertRedirects(self.client.get(legacy_results), url)
        self.assertRedirects(self.client.get(self.url + 'errors/'), url.replace('results/', 'errors/'))
        response = self.client.post(legacy_results, {'row': 0}, follow=True)
        self.assertEqual(response.redirect_chain, [(url, 307)])
        self.assertEqual(response.json()['status'], 'imported')

    def test_legacy_session_results_receive_a_numerical_run(self):
        self.upload()
        session = self.client.session
        session[self.prefix.replace('csv_', 'csv_import_', 1)].update(started=True, rows=[], team_choices=[])
        session.save()
        response = self.client.get(self.url + 'results/')
        run = CSVImportRun.objects.get()
        self.assertRedirects(response, reverse_tournament('importer-csv-results', self.tournament, kwargs={'run_id': run.pk}))
        self.assertEqual(run.state, {'rows': [], 'team_choices': []})

    def test_row_and_progress_commit_together(self):
        self.preview()
        url = self.finish([self.row()])
        with patch.object(CSVImportRun, 'save', side_effect=IntegrityError('Progress write failed')):
            with self.assertRaises(IntegrityError):
                self.client.post(url, {'row': 0})
        self.assertFalse(Team.objects.exists())
        self.assertFalse(Speaker.objects.exists())
        self.assertEqual(self.client.get(url).context['rows'][0]['status'], 'pending')
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Team.objects.count(), 1)

    def test_results_survive_a_stale_session_save(self):
        self.preview()
        first_url = self.finish([self.row()])
        self.preview(text='Team,Institution,Speaker 1 name,Speaker 1 email\nB,EU,Bob,bob@example.com\n')
        second_url = self.finish([self.row(reference='B', speaker_1_name='Bob', speaker_1_email='bob@example.com')])
        stale_session = self.client.session
        self.assertEqual(self.client.post(first_url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(self.client.post(second_url, {'row': 0}).json()['status'], 'imported')
        stale_session['other_update'] = True
        stale_session.save()
        for url in (first_url, second_url):
            self.assertEqual(self.client.get(url).context['rows'][0]['status'], 'imported')
        self.assertEqual(Team.objects.count(), 2)

    def test_teams_without_speakers(self):
        self.preview(speakers=0)
        url = self.finish([self.row(speaker_1_name='', speaker_1_email='')])
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Team.objects.count(), 1)
        self.assertFalse(Speaker.objects.exists())

    def test_skip_invalid_row_preserves_other_registration(self):
        self.preview(text='Team,Institution,Speaker 1 name,Speaker 1 email\nA,EU,Alice,alice@example.com\nB,EU,,bad\n')
        url = self.finish([self.row(), self.row(reference='B', speaker_1_name='', speaker_1_email='bad', DELETE='on')])
        self.assertEqual(self.client.post(url, {'row': 1}).json()['status'], 'skipped')
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Team.objects.count(), 1)

    def test_duplicate_rows_and_missing_speaker_name_block_preview(self):
        data = self.preview_data([self.row(), self.row()])
        forms = CSVPreviewFormSet(data=data, prefix='preview', initial=[{}, {}],
            form_kwargs={'tournament': self.tournament, 'slots': 1})
        self.assertFalse(forms.is_valid())
        self.assertIn('reference', forms.forms[1].errors)
        form = CSVTeamForm(self.tournament, data=self.row(speaker_1_name=''), slots=1)
        self.assertFalse(form.is_valid())
        self.assertIn('speaker_1_name', form.errors)

    def test_invalid_prefix_is_not_silently_true(self):
        form = CSVTeamForm(self.tournament, data=self.row(use_institution_prefix='perhaps'), slots=1)
        self.assertFalse(form.is_valid())
        self.assertIn('use_institution_prefix', form.errors)

    def test_registration_rolls_back_if_speaker_setup_fails(self):
        form = CSVTeamForm(self.tournament, data=self.row(), slots=1)
        self.assertTrue(form.is_valid(), form.errors)
        with patch('importer.csv.types.populate_url_keys', side_effect=ValidationError('failure')):
            with self.assertRaises(ValidationError):
                CSV_TYPES['team'].save(form, self.user)
        self.assertFalse(Team.objects.exists())
        self.assertFalse(Speaker.objects.exists())

    def test_changed_database_is_checked_before_import(self):
        self.preview()
        url = self.finish([self.row()])
        Team.objects.create(tournament=self.tournament, institution=self.institution, reference='A')
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'failed')
        self.assertEqual(Team.objects.count(), 1)

    def test_other_user_and_tournament_cannot_use_draft(self):
        self.preview()
        other = Tournament.objects.create(slug='other')
        other.current_round = Round.objects.create(tournament=other, seq=1, name='Round 1', abbreviation='R1')
        other.save()
        self.assertEqual(self.client.get(self.url.replace(self.tournament.slug, other.slug)).status_code, 404)
        results_url = self.finish([self.row()])
        self.assertEqual(self.client.get(results_url.replace(self.tournament.slug, other.slug)).status_code, 404)
        self.client.force_login(get_user_model().objects.create_superuser('other', 'other@example.com', 'password'))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(self.url + 'results/').status_code, 404)
        self.assertEqual(self.client.get(results_url).status_code, 404)

    def test_import_endpoints_require_admin(self):
        self.client.force_login(get_user_model().objects.create_user('ordinary', password='password'))
        endpoints = [
            ('upload', reverse_tournament('importer-csv-upload', self.tournament)),
            ('template', reverse_tournament('importer-csv-template', self.tournament, kwargs={'template_key': 'teams'})),
        ]
        for endpoint, url in endpoints:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_file_types_and_templates_follow_import_permissions(self):
        self.user.is_superuser = False
        self.user.save(update_fields=['is_superuser'])
        group = Group.objects.create(tournament=self.tournament, name='Team registration', permissions=[Permission.ADD_TEAMS])
        group.users.add(self.user)
        types = self.upload().context['wizard']['form']
        self.assertEqual([key for key, label in types['file_0'].field.choices], ['', 'team', 'speaker'])
        response = self.step('types', {'types-file_0': 'venue'})
        self.assertEqual(response.context['wizard']['steps'].current, 'types')
        self.assertTrue(response.context['wizard']['form']['file_0'].errors)
        rooms_template = reverse_tournament('importer-csv-template', self.tournament, kwargs={'template_key': 'venues'})
        self.assertEqual(self.client.get(rooms_template).status_code, 404)

    def test_room_category_permission_is_rechecked_at_execution(self):
        self.user.is_superuser = False
        self.user.save(update_fields=['is_superuser'])
        self.user.userpermission_set.create(tournament=self.tournament, permission=Permission.ADD_ROOMS)
        category = VenueCategory.objects.create(tournament=self.tournament, name='Main')
        response = self.client.post(reverse_tournament('importer-csv-upload', self.tournament), {
            'files': SimpleUploadedFile('venues.csv', b'name,category,priority\nRoom A,Main,10\n'), 'encoding': 'utf-8-sig',
            'delimiter': ',', 'header_row': 1,
        })
        self.assertEqual(response.status_code, 302)
        self.url = response.url
        self.prefix = self.client.get(self.url).context['wizard']['management_form'].prefix
        self.step('types', {'types-file_0': 'venue'})
        response = self.step('mapping', {'mapping-column_0_0': 'name', 'mapping-column_0_1': 'category',
            'mapping-column_0_2': 'priority'})
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        self.assertContains(response, 'This row requires permission to edit room categories.')
        permission = self.user.userpermission_set.create(tournament=self.tournament, permission=Permission.EDIT_ROOMCATEGORIES)
        url = self.finish([{'name': 'Room A', 'category': category.pk, 'priority': 10}])
        permission.delete()
        response = self.client.post(url, {'row': 0})
        self.assertEqual(response.status_code, 403)
        self.assertIn('edit room categories', response.json()['error'])
        self.assertFalse(Venue.objects.exists())
        self.assertEqual(self.client.get(url).context['rows'][0]['status'], 'pending')

    def test_upload_pads_short_rows_and_rejects_extra_cells(self):
        form = CSVUploadForm(data={'encoding': 'utf-8-sig', 'delimiter': ';', 'header_row': 1}, files={
            'files': SimpleUploadedFile('teams.csv', '\ufeffTeam;Notes\nA;"hello\nworld"\nB\n'.encode()),
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['parsed'][0]['rows'], [
            {'line': 3, 'values': ['A', 'hello\nworld']}, {'line': 4, 'values': ['B', '']},
        ])
        form = CSVUploadForm(data={'encoding': 'utf-8-sig', 'delimiter': ',', 'header_row': 1}, files={
            'files': SimpleUploadedFile('teams.csv', b'Team,Notes\nA,B,C\n'),
        })
        self.assertFalse(form.is_valid())

    def separate_speaker_preview(self, existing=False):
        files = [SimpleUploadedFile('speakers.csv', b'Name,Email,Team,Institution\nBob,bob@example.com,A,EU\n')]
        if not existing:
            # Deliberately upload speakers first: execution must still create teams first.
            files.append(SimpleUploadedFile('teams.csv', b'Team,Institution\nA,EU\n'))
        response = self.client.post(reverse_tournament('importer-csv-upload', self.tournament), {
            'files': files, 'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1})
        self.url = response.url
        response = self.client.get(self.url)
        self.prefix = response.context['wizard']['management_form'].prefix
        self.step('types', {'types-file_0': 'speaker', **({} if existing else {'types-file_1': 'team'})})
        mapping = {'mapping-column_0_0': 'name', 'mapping-column_0_1': 'email', 'mapping-column_0_2': 'team',
            'mapping-column_0_3': 'institution'}
        if not existing:
            mapping.update({'mapping-column_1_0': 'reference', 'mapping-column_1_1': 'institution'})
        response = self.step('mapping', mapping)
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        token = response.context['wizard']['form'].forms[0]['team'].value()
        self.speaker_token = token

    def test_separate_speaker_links_to_uploaded_team_and_waits_for_it(self):
        self.separate_speaker_preview()
        url = self.finish([{'name': 'Bob', 'email': 'bob@example.com', 'team': self.speaker_token}, self.row()])
        self.assertEqual(self.client.post(url, {'row': 0}).status_code, 409)
        self.assertEqual(self.client.post(url, {'row': 1}).json()['status'], 'imported')
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Speaker.objects.get().team, Team.objects.get())

    def test_separate_speaker_links_to_existing_team(self):
        team = Team.objects.create(tournament=self.tournament, institution=self.institution, reference='A')
        self.separate_speaker_preview(existing=True)
        response = self.step('preview', self.preview_data([{'name': 'Bob', 'email': '', 'team': self.speaker_token}]))
        self.assertEqual(response.context['wizard']['steps'].current, 'confirm')
        url = self.step('confirm', {'confirm-confirm': 'on'}).url
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Speaker.objects.get().team, team)

    def test_skipped_team_is_flagged_before_confirming(self):
        self.separate_speaker_preview()
        rows = [{'name': 'Bob', 'email': '', 'team': self.speaker_token}, self.row(DELETE='on')]
        response = self.step('preview', self.preview_data(rows))
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        self.assertIn('linked row is skipped', str(response.context['wizard']['form'].forms[0].errors))
        self.assertEqual(response.context['file_groups'][0]['attention_count'], 1)
        self.assertFalse(Team.objects.exists())
        rows[0]['DELETE'] = 'on'
        url = self.finish(rows)
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'skipped')
        self.assertFalse(Speaker.objects.exists())

    def test_failed_team_still_blocks_speaker_during_execution(self):
        row = {'kind': 'speaker', 'status': 'pending', 'data': {'name': 'Bob', 'team': 'row:1'}}
        process_csv_row(self.tournament, self.user,
            {'rows': [row, {'status': 'failed'}], 'team_choices': [('row:1', 'Uploaded team')]}, row)
        self.assertEqual(row['status'], 'blocked')
        self.assertFalse(Speaker.objects.exists())

    def test_separate_speaker_cannot_select_other_tournament_team(self):
        other = Tournament.objects.create(slug='foreign-team')
        team = Team.objects.create(tournament=other, institution=self.institution, reference='Foreign')
        self.separate_speaker_preview()
        response = self.step('preview', self.preview_data([{'name': 'Bob', 'team': f'existing:{team.pk}'}, self.row()]))
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        self.assertIn('team', response.context['wizard']['form'].forms[0].errors)
        self.assertFalse(Speaker.objects.exists())

    def test_preview_shows_mapped_errors_before_submission(self):
        response = self.preview(text='Team,Institution,Speaker 1 name,Speaker 1 email\nA,EU,,bad-email\n')
        form = response.context['wizard']['form'].forms[0]
        self.assertIn('speaker_1_email', form.errors)

    def test_bulk_skip_validates_current_edits_in_the_selected_file(self):
        self.separate_speaker_preview()
        speaker = {'name': 'Bob', 'email': 'bad', 'team': self.speaker_token}
        response = self.step('preview', self.preview_data([speaker, self.row()]))
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        speaker['email'] = 'bob@example.com'
        response = self.step('preview', {**self.preview_data([speaker, self.row()]),
            'csv_skip_invalid': '0'})
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        first, second = response.context['wizard']['form'].forms
        self.assertFalse(first['DELETE'].value())
        self.assertFalse(second['DELETE'].value())
        self.assertFalse(first.errors)
        self.assertEqual(response.context['csv_vue_data']['active_file'], 0)

        speaker['email'] = 'bad'
        response = self.step('preview', {**self.preview_data([speaker, self.row(seed='bad')]),
            'csv_skip_invalid': '1'})
        self.assertFalse(response.context['wizard']['form'].forms[0]['DELETE'].value())
        self.assertTrue(response.context['wizard']['form'].forms[1]['DELETE'].value())
        self.assertTrue(self.client.get(self.url).context['wizard']['form'].forms[1]['DELETE'].value())
        self.assertFalse(Team.objects.exists())

    def test_back_navigation_keeps_preview_edits(self):
        self.preview()
        data = self.preview_data([self.row(reference='Edited')])
        self.step('preview', {**data, 'wizard_goto_step': 'mapping'})
        response = self.step('mapping', {'mapping-column_0_0': 'reference', 'mapping-column_0_1': 'institution',
            'mapping-column_0_2': 'speaker_1_name', 'mapping-column_0_3': 'speaker_1_email'})
        self.assertEqual(response.context['wizard']['form'].forms[0]['reference'].value(), 'Edited')

    def test_refresh_retains_draft_and_unskipping_revalidates(self):
        self.preview(text='Team,Institution,Speaker 1 name,Speaker 1 email\nA,EU,Alice,bad\n')
        self.assertEqual(self.client.get(self.url).context['wizard']['steps'].current, 'preview')
        self.step('preview', self.preview_data([self.row(speaker_1_email='bad', DELETE='on')]))
        response = self.step('confirm', {'wizard_goto_step': 'preview'})
        self.assertTrue(response.context['wizard']['form'].forms[0]['DELETE'].value())
        response = self.step('preview', self.preview_data([self.row(speaker_1_email='bad')]))
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        self.assertIn('speaker_1_email', response.context['wizard']['form'].forms[0].errors)

    def test_filename_detection_is_case_insensitive_and_editable(self):
        self.assertEqual(guess_file_type('TEAMS.csv'), 'team')
        self.assertEqual(guess_file_type('Registration_SpEaKeRs_2026.csv'), 'speaker')
        self.assertEqual(guess_file_type('responses.csv'), '')
        self.assertEqual(guess_file_type('teams-and-speakers.csv'), '')
        form = CSVTypesForm(data={'file_0': 'team'}, sources=[{'name': 'speakers.csv'}])
        self.assertEqual(form['file_0'].initial, 'speaker')
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['file_0'], 'team')
        self.assertEqual(len(form.fields), 1)

    def test_mapping_has_a_card_for_each_file(self):
        self.separate_speaker_preview()
        response = self.step('preview', {'wizard_goto_step': 'mapping'})
        groups = response.context['wizard']['form'].file_groups
        self.assertEqual([(group['name'], str(group['type_label'])) for group in groups],
            [('speakers.csv', 'Speakers'), ('teams.csv', 'Teams')])
        self.assertContains(response, 'data-csv-mapping-file', count=2)
        self.assertEqual(str(response.context['csv_vue_data']['files'][0]['type_label']), 'Speakers')
        self.assertEqual(response.context['page_emoji'], '📄')
        self.assertIn('Map CSV columns', str(response.context['page_title']))

    def test_inline_speaker_fields_are_inferred_per_file(self):
        self.upload('Team,First person,Second person\nA,Alice,Bob\n')
        self.step('types', {'types-file_0': 'team'})
        response = self.step('mapping', {'mapping-column_0_0': 'reference',
            'mapping-column_0_1': 'speaker_1_name', 'mapping-column_0_2': 'speaker_2_name'})
        form = response.context['wizard']['form'].forms[0]
        self.assertEqual(form.slots, 2)
        self.assertEqual(form['speaker_2_name'].value(), 'Bob')
        self.assertNotIn('speaker_3_name', form.fields)
        url = self.finish([self.row(institution='', speaker_1_name='Alice', speaker_1_email='',
            speaker_2_name='Bob', speaker_2_email='', use_institution_prefix='False')])
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(set(Speaker.objects.values_list('name', flat=True)), {'Alice', 'Bob'})

    def test_registered_type_uses_wizard_and_execution_without_view_changes(self):
        class GuestCSVType(SpeakerCSVType):
            key = 'guest'
            label = 'Guest speakers'
            filename_words = ('guests',)

        team = Team.objects.create(tournament=self.tournament, institution=self.institution, reference='A')
        with patch.dict(CSV_TYPES):
            register_csv_type(GuestCSVType())
            self.assertEqual(guess_file_type('guests.csv'), 'guest')
            self.upload('Name,Team\nGuest,A\n')
            self.step('types', {'types-file_0': 'guest'})
            self.step('mapping', {'mapping-column_0_0': 'name', 'mapping-column_0_1': 'team'})
            response = self.step('preview', self.preview_data([{'name': 'Guest', 'email': '', 'team': f'existing:{team.pk}'}]))
            self.assertEqual(response.context['wizard']['steps'].current, 'confirm')
            url = self.step('confirm', {'confirm-confirm': 'on'}).url
            self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
            self.assertEqual(Speaker.objects.get().team, team)

    def test_upload_requires_files_and_uses_title_mixin(self):
        url = reverse_tournament('importer-csv-upload', self.tournament)
        response = self.client.get(url)
        self.assertEqual(str(response.context['page_title']), 'CSV Importer')
        self.assertEqual(response.context['page_emoji'], '📄')
        response = self.client.post(url, {'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1})
        self.assertEqual(response.status_code, 200)
        self.assertIn('files', response.context['form'].errors)

    def test_speaker_only_csv_creates_one_shared_team(self):
        self.upload('name,team_name,institution,prefix\nAlice,A,EU,yes\nBob,A,EU,yes\n')
        self.step('types', {'types-file_0': 'speaker'})
        response = self.step('mapping', {'mapping-column_0_0': 'name', 'mapping-column_0_1': 'team',
            'mapping-column_0_2': 'institution', 'mapping-column_0_3': 'use_institution_prefix'})
        self.assertEqual(response.context['wizard']['steps'].current, 'preview')
        forms = response.context['wizard']['form']
        self.assertTrue(forms.is_valid(), forms.errors)
        self.assertEqual(forms.forms[0]['team'].value(), 'new')
        rows = [CSV_TYPES['speaker'].serialize(form.cleaned_data) for form in forms.forms]
        url = self.finish(rows)
        for index in range(2):
            self.assertEqual(self.client.post(url, {'row': index}).json()['status'], 'imported')
        self.assertEqual(Team.objects.count(), 1)
        self.assertEqual(Team.objects.get().short_name, 'EU A')
        self.assertEqual(Speaker.objects.count(), 2)

    def test_new_team_and_first_speaker_roll_back_together(self):
        self.separate_speaker_preview(existing=True)
        url = self.finish([{'name': 'Bob', 'team': 'new', 'team_name': 'A',
            'institution': self.institution.pk, 'use_institution_prefix': 'False'}])
        with patch('importer.csv.types.populate_url_keys', side_effect=ValidationError('failure')):
            self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'failed')
        self.assertFalse(Team.objects.exists())
        self.assertFalse(Speaker.objects.exists())

    def test_unmatched_institution_is_a_preview_error_and_can_be_skipped(self):
        response = self.preview(text='Team,Institution\nA,Unknown university\n', speakers=0)
        form = response.context['wizard']['form'].forms[0]
        self.assertIn('institution', form.errors)
        self.assertEqual(form['institution'].value(), 'unresolved:Unknown university')
        url = self.finish([self.row(institution='unresolved:Unknown university', DELETE='on')])
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'skipped')

    def test_ambiguous_team_requires_preview_selection(self):
        for reference in ('A', 'EU A'):
            Team.objects.create(tournament=self.tournament, institution=self.institution,
                reference=reference, use_institution_prefix=True)
        self.upload('name,team_name,institution\nAlice,EU A,EU\n')
        self.step('types', {'types-file_0': 'speaker'})
        response = self.step('mapping', {'mapping-column_0_0': 'name', 'mapping-column_0_1': 'team',
            'mapping-column_0_2': 'institution'})
        self.assertIn('team', response.context['wizard']['form'].forms[0].errors)

    def test_edited_new_team_reference_links_to_edited_uploaded_team(self):
        self.separate_speaker_preview()
        url = self.finish([{'name': 'Bob', 'team': 'new', 'team_name': 'Edited',
            'institution': self.institution.pk, 'use_institution_prefix': 'False'}, self.row(reference='Edited')])
        self.assertEqual(self.client.post(url, {'row': 0}).status_code, 409)
        self.assertEqual(self.client.post(url, {'row': 1}).json()['status'], 'imported')
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Team.objects.count(), 1)
        self.assertEqual(Speaker.objects.get().team.reference, 'Edited')

    def test_speaker_team_identity_includes_institution(self):
        rows = [{'kind': 'speaker', 'status': 'pending', 'data': {'name': name, 'team': 'new',
            'team_name': 'A', 'institution': institution, 'use_institution_prefix': 'False'}}
            for name, institution in [('Alice', ''), ('Bob', ''), ('Alice', self.institution.pk)]]
        draft = {'rows': rows, 'team_choices': []}
        for row in rows:
            process_csv_row(self.tournament, self.user, draft, row)
            self.assertEqual(row['status'], 'imported', row)
        self.assertEqual(Team.objects.count(), 2)
        self.assertEqual(Speaker.objects.filter(team__institution=None).count(), 2)

    def test_file_previews_group_rows_and_keep_all_edit_controls(self):
        self.separate_speaker_preview()
        response = self.client.get(self.url)
        groups = response.context['file_groups']
        self.assertEqual([group['name'] for group in groups], ['speakers.csv', 'teams.csv'])
        self.assertEqual(groups[0]['rows'][0]['name'], 'Bob')
        self.assertEqual(groups[0]['rows'][0]['source']['file'], 'speakers.csv')
        self.assertIn('teams.csv', str(groups[0]['rows'][0]['related']))
        self.assertContains(response, 'data-csv-panel=', count=2)
        self.assertContains(response, 'name="preview-0-name"')
        self.assertContains(response, 'name="preview-1-reference"')
        self.assertFalse(Team.objects.exists())

    def test_confirmation_counts_inline_speakers_and_source_rows_separately(self):
        self.preview()
        response = self.step('preview', self.preview_data([self.row()]))
        self.assertEqual(response.context['import_count'], 1)
        self.assertEqual({str(item['label']): item['count'] for item in response.context['object_counts']},
            {'Team': 1, 'Speaker': 1})
        self.assertFalse(Team.objects.exists())

    def test_multiple_files_of_the_same_type_are_supported(self):
        form = CSVUploadForm(data={'encoding': 'utf-8-sig', 'delimiter': ',', 'header_row': 1}, files={
            'files': [SimpleUploadedFile(f'teams-{index}.csv', b'Team\nExample\n') for index in range(14)]})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(len(form.cleaned_data['parsed']), 14)

    def test_preview_reference_queries_do_not_grow_with_rows(self):
        references = ImportReferences(self.tournament)
        with CaptureQueriesContext(connection) as queries:
            for index in range(20):
                form = CSVTeamForm(self.tournament, references=references, data={
                    'reference': f'Team {index}', 'institution': self.institution.pk,
                    'use_institution_prefix': 'False', 'seed': ''})
                self.assertTrue(form.is_valid(), form.errors)
                str(form['institution'])
        self.assertEqual(sum(query['sql'].startswith('SELECT') for query in queries), 2)

    def test_speaker_reference_queries_do_not_grow_with_rows(self):
        team = Team.objects.create(tournament=self.tournament, institution=self.institution, reference='Existing')
        Speaker.objects.create(team=team, name='Duplicate')
        references = ImportReferences(self.tournament)
        with CaptureQueriesContext(connection) as queries:
            for index in range(20):
                form = CSVSpeakerForm(self.tournament, references=references,
                    team_choices=[(f'existing:{team.pk}', 'Existing')], data={
                        'name': 'Duplicate', 'team': f'existing:{team.pk}', 'institution': self.institution.pk})
                self.assertFalse(form.is_valid())
                self.assertIn('name', form.errors)
                str(form['institution'])
        self.assertEqual(sum(query['sql'].startswith('SELECT') for query in queries), 2)

    def test_context_resolves_repeated_names_across_files_without_extra_queries(self):
        Team.objects.create(tournament=self.tournament, institution=self.institution, reference='Existing', use_institution_prefix=True)
        rows = [{'kind': 'speaker', 'file_index': index, 'values': {'institution': 'EU', 'team': 'Existing'}} for index in range(20)]
        with CaptureQueriesContext(connection) as queries:
            context = CSVImportContext(self.tournament, rows)
            self.assertEqual(set(context.institutions.values()), {self.institution.pk})
            self.assertTrue(all(context.match_team(row).startswith('existing:') for row in rows))
        self.assertEqual(sum(query['sql'].startswith('SELECT') for query in queries), 2)

    def test_cached_institution_lookup_preserves_ambiguity(self):
        Institution.objects.create(name='EU', code='OTHER')
        with self.assertRaises(Institution.MultipleObjectsReturned):
            ImportReferences(self.tournament).lookup_institution('EU')

    def test_file_limits_are_field_errors(self):
        data = {'encoding': 'utf-8-sig', 'delimiter': ',', 'header_row': 1}
        oversized = SimpleUploadedFile('teams.csv', b'Team\nA\n')
        oversized.size = CSV_MAX_FILE_SIZE + 1
        for files in ([oversized], [SimpleUploadedFile(f'teams-{i}.csv', b'Team\nA\n') for i in range(CSV_MAX_FILES + 1)]):
            with self.subTest(files=len(files)):
                form = CSVUploadForm(data=data, files={'files': files})
                self.assertFalse(form.is_valid())
                self.assertIn('files', form.errors)
                self.assertNotIn('__all__', form.errors)

    def test_total_row_limit_spans_files(self):
        form = CSVUploadForm(data={'encoding': 'utf-8-sig', 'delimiter': ',', 'header_row': 1}, files={'files': [
            SimpleUploadedFile('teams.csv', ('Team\n' + 'A\n' * CSV_MAX_ROWS).encode()),
            SimpleUploadedFile('speakers.csv', b'Name\nAlice\n')]})
        self.assertFalse(form.is_valid())
        self.assertIn('rows in total', str(form.errors))

    def test_step_links_only_navigate_back_and_preserve_edits(self):
        response = self.preview()
        steps = response.context['csv_vue_data']['steps']
        self.assertEqual([step['value'] for step in steps[1:]], ['types', 'mapping', None, None])
        self.assertContains(response, '<wizard-steps')
        response = self.step('preview', {**self.preview_data([self.row(reference='Edited')]), 'wizard_goto_step': 'types'})
        self.assertEqual(response.context['wizard']['steps'].current, 'types')
        self.step('types', {'types-file_0': 'team'})
        response = self.step('mapping', {'mapping-column_0_0': 'reference', 'mapping-column_0_1': 'institution',
            'mapping-column_0_2': 'speaker_1_name', 'mapping-column_0_3': 'speaker_1_email'})
        self.assertEqual(response.context['wizard']['form'].forms[0]['reference'].value(), 'Edited')

    def test_step_navigation_cannot_jump_ahead(self):
        self.upload()
        response = self.step('types', {'wizard_goto_step': 'confirm'})
        self.assertEqual(response.context['wizard']['steps'].current, 'types')
        self.assertFalse(Team.objects.exists())

    def test_pending_dependency_response_does_not_expose_exception(self):
        self.preview()
        url = self.finish([self.row()])
        with patch('importer.csv.views.process_csv_row', side_effect=DependencyPendingError('private exception detail')):
            response = self.client.post(url, {'row': 0})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json()['error'])
        self.assertNotContains(response, 'private exception detail', status_code=409)

    def edit_files(self, step, values, keep_indices=None, additions=()):
        response = self.step(step, {**values, 'wizard_goto_step': 'upload'})
        self.assertEqual(response.status_code, 302)
        upload_url = response.url
        response = self.client.get(upload_url)
        retained = response.context['csv_vue_data']['retained_files']
        keep_indices = range(len(retained)) if keep_indices is None else keep_indices
        response = self.client.post(upload_url, {
            'retained_files': [retained[index]['id'] for index in keep_indices],
            'files': list(additions), 'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1})
        self.assertRedirects(response, self.url)
        return self.client.get(self.url)

    def test_return_to_upload_keeps_files_mapping_and_unsaved_preview_edits(self):
        self.preview()
        response = self.edit_files('preview', self.preview_data([self.row(reference='Edited', DELETE='on')]))
        self.assertEqual(response.context['files'][0]['name'], 'teams.csv')
        self.step('types', {'types-file_0': 'team'})
        response = self.client.get(self.url)
        self.assertEqual(response.context['wizard']['form']['column_0_2'].value(), 'speaker_1_name')
        response = self.step('mapping', {'mapping-column_0_0': 'reference', 'mapping-column_0_1': 'institution',
            'mapping-column_0_2': 'speaker_1_name', 'mapping-column_0_3': 'speaker_1_email'})
        form = response.context['wizard']['form'].forms[0]
        self.assertEqual(form['reference'].value(), 'Edited')
        self.assertTrue(form['DELETE'].value())

    def test_adding_files_preserves_existing_edits_and_suggests_new_mappings(self):
        self.preview()
        self.edit_files('preview', self.preview_data([self.row(reference='Edited')]), additions=[
            SimpleUploadedFile('speakers.csv', b'Name,Team,Institution\nBob,B,EU\n')])
        response = self.step('types', {'types-file_0': 'team', 'types-file_1': 'speaker'})
        form = response.context['wizard']['form']
        self.assertEqual(form['column_0_2'].value(), 'speaker_1_name')
        self.assertEqual(form['column_1_0'].value(), 'name')
        response = self.step('mapping', {field.html_name: field.value() for field in form})
        forms = response.context['wizard']['form'].forms
        self.assertEqual(forms[0]['reference'].value(), 'Edited')
        self.assertEqual(forms[1]['name'].value(), 'Bob')
        self.assertTrue(response.context['wizard']['form'].is_valid())

    def test_removing_file_reindexes_rows_and_team_references(self):
        response = self.client.post(reverse_tournament('importer-csv-upload', self.tournament), {
            'files': [SimpleUploadedFile('unused-teams.csv', b'Team\nUnused\n'),
                SimpleUploadedFile('speakers.csv', b'Name,Team,Institution\nBob,A,EU\n'),
                SimpleUploadedFile('teams.csv', b'Team,Institution\nA,EU\n')],
            'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1})
        self.url = response.url
        self.prefix = self.client.get(self.url).context['wizard']['management_form'].prefix
        self.step('types', {'types-file_0': 'team', 'types-file_1': 'speaker', 'types-file_2': 'team'})
        response = self.step('mapping', {'mapping-column_0_0': 'reference', 'mapping-column_1_0': 'name',
            'mapping-column_1_1': 'team', 'mapping-column_1_2': 'institution',
            'mapping-column_2_0': 'reference', 'mapping-column_2_1': 'institution'})
        self.assertEqual(response.context['wizard']['form'].forms[1]['team'].value(), 'row:2')
        self.edit_files('preview', self.preview_data([self.row(reference='Unused'),
            {'name': 'Edited Bob', 'team': 'row:2'}, self.row(reference='Edited A')]), keep_indices=[1, 2])
        response = self.step('types', {'types-file_0': 'speaker', 'types-file_1': 'team'})
        form = response.context['wizard']['form']
        response = self.step('mapping', {field.html_name: field.value() for field in form})
        forms = response.context['wizard']['form'].forms
        self.assertEqual(forms[0]['name'].value(), 'Edited Bob')
        self.assertEqual(forms[0]['team'].value(), 'row:1')
        self.assertEqual(forms[1]['reference'].value(), 'Edited A')
        self.assertTrue(response.context['wizard']['form'].is_valid(), response.context['wizard']['form'].errors)
        rows = [CSV_TYPES[kind].serialize(form.cleaned_data) for kind, form in zip(('speaker', 'team'), forms)]
        url = self.finish([{key: '' if value is None else value for key, value in row.items()} for row in rows])
        self.assertEqual(self.client.post(url, {'row': 1}).json()['status'], 'imported')
        self.assertEqual(self.client.post(url, {'row': 0}).json()['status'], 'imported')
        self.assertEqual(Speaker.objects.get().team.reference, 'Edited A')

    def test_removed_team_file_requires_speaker_reference_correction(self):
        self.separate_speaker_preview()
        self.edit_files('preview', self.preview_data([{'name': 'Bob', 'team': self.speaker_token}, self.row()]), keep_indices=[0])
        response = self.step('types', {'types-file_0': 'speaker'})
        form = response.context['wizard']['form']
        response = self.step('mapping', {field.html_name: field.value() for field in form})
        form = response.context['wizard']['form'].forms[0]
        self.assertEqual(form['team'].value(), 'removed')
        self.assertIn('team', form.errors)
        self.assertIn('team file was removed', str(form.errors))
        self.assertFalse(Team.objects.exists())

    def test_changing_one_mapping_keeps_other_file_edits(self):
        self.separate_speaker_preview()
        self.step('preview', {**self.preview_data([{'name': 'Edited Bob', 'team': self.speaker_token}, self.row(reference='Edited A')]),
            'wizard_goto_step': 'mapping'})
        response = self.step('mapping', {'mapping-column_0_0': 'name', 'mapping-column_0_1': '', 'mapping-column_0_2': 'team',
            'mapping-column_0_3': 'institution', 'mapping-column_1_0': 'reference', 'mapping-column_1_1': 'institution'})
        forms = response.context['wizard']['form'].forms
        self.assertEqual(forms[0]['name'].value(), 'Bob')
        self.assertEqual(forms[1]['reference'].value(), 'Edited A')

    def test_upload_edit_rejects_unknown_ids_and_empty_selection(self):
        self.upload()
        response = self.step('types', {'wizard_goto_step': 'upload'})
        url = response.url
        self.assertEqual(self.client.get(url).status_code, 200)
        for identifiers in ([], ['not-a-file-in-this-draft']):
            response = self.client.post(url, {'retained_files': identifiers,
                'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
        self.assertEqual(len(self.client.get(self.url).context['files']), 1)

    def test_upload_edit_is_unavailable_after_confirmation(self):
        self.preview()
        url = self.finish([self.row()])
        edit_url = self.url + 'uploads/'
        self.assertRedirects(self.client.get(edit_url), url)
        self.assertRedirects(self.client.post(edit_url, {}), url)

    def test_same_filename_files_are_retained_by_identity(self):
        response = self.client.post(reverse_tournament('importer-csv-upload', self.tournament), {
            'files': [SimpleUploadedFile('teams.csv', b'Team\nFirst\n'), SimpleUploadedFile('teams.csv', b'Team\nSecond\n')],
            'encoding': 'utf-8-sig', 'delimiter': '', 'header_row': 1})
        self.url = response.url
        self.prefix = self.client.get(self.url).context['wizard']['management_form'].prefix
        self.step('types', {'types-file_0': 'team', 'types-file_1': 'team'})
        self.step('mapping', {'mapping-column_0_0': 'reference', 'mapping-column_1_0': 'reference'})
        self.edit_files('preview', self.preview_data([self.row(reference='First'), self.row(reference='Second edited', DELETE='on')]),
            keep_indices=[1])
        response = self.step('types', {'types-file_0': 'team'})
        form = response.context['wizard']['form']
        response = self.step('mapping', {field.html_name: field.value() for field in form})
        row = response.context['wizard']['form'].forms[0]
        self.assertEqual(row['reference'].value(), 'Second edited')
        self.assertTrue(row['DELETE'].value())

    def test_return_to_upload_keeps_format_options(self):
        self.upload('Team,Institution\nA,EU\n')
        response = self.step('types', {'wizard_goto_step': 'upload'})
        url = response.url
        response = self.client.get(url)
        retained = response.context['csv_vue_data']['retained_files'][0]['id']
        self.client.post(url, {'retained_files': [retained], 'encoding': 'cp1252', 'delimiter': ';', 'header_row': 2})
        response = self.step('types', {'wizard_goto_step': 'upload'})
        form = self.client.get(response.url).context['form']
        self.assertEqual(form['encoding'].value(), 'cp1252')
        self.assertEqual(form['delimiter'].value(), ';')
        self.assertEqual(form['header_row'].value(), 2)

    def test_legacy_draft_files_receive_ids_without_losing_edits(self):
        self.preview()
        session = self.client.session
        draft_key = self.prefix.replace('csv_', 'csv_import_', 1)
        for source in session[draft_key]['files']:
            source.pop('id')
        session['wizard_' + self.prefix]['extra_data'].pop('validated_steps')
        session.save()
        response = self.edit_files('preview', self.preview_data([self.row(reference='Legacy edit')]))
        self.assertTrue(response.context['files'][0]['id'])
        response = self.step('types', {'types-file_0': 'team'})
        form = response.context['wizard']['form']
        response = self.step('mapping', {field.html_name: field.value() for field in form})
        self.assertEqual(response.context['wizard']['form'].forms[0]['reference'].value(), 'Legacy edit')
