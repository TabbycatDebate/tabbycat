import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import override_settings, RequestFactory, SimpleTestCase, TestCase

from utils.tables import BaseTableBuilder
from utils.tests import CompletedTournamentTestMixin
from utils.views import VueTableTemplateView


@override_settings(STORAGES=settings.STORAGES | {
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class VueTableTemplateViewTest(SimpleTestCase):
    data_script = '<script id="vue-tables-data" type="application/json">'

    def render_tables(self, tables):
        view = VueTableTemplateView()
        view.setup(RequestFactory().get('/'))
        view.get_tables = lambda: tables
        return render_to_string(view.template_name, view.get_context_data())

    def get_payload(self, html):
        self.assertIn(self.data_script, html)
        return html.split(self.data_script, 1)[1].split('</script>', 1)[0]

    def test_populated_table_is_delivered_as_json(self):
        table = BaseTableBuilder(title='Example & </script>')
        table.add_column({'key': 'name', 'title': 'Name'}, ['Example row'])

        payload = self.get_payload(self.render_tables([table]))

        self.assertEqual(json.loads(payload), [table.jsondict()])
        self.assertIn(r'\u003C/script\u003E', payload)

    def test_empty_table_keeps_its_headers_and_empty_message(self):
        table = BaseTableBuilder(empty_title='No entries yet')
        table.add_column({'key': 'name', 'title': 'Name'}, [])

        self.assertEqual(json.loads(self.get_payload(self.render_tables([table]))), [table.jsondict()])

    def test_no_tables_is_an_empty_array(self):
        self.assertEqual(json.loads(self.get_payload(self.render_tables([]))), [])

    def test_missing_table_context_omits_the_payload(self):
        html = render_to_string(VueTableTemplateView.template_name)

        self.assertNotIn(self.data_script, html)


class StandaloneVuePayloadTest(CompletedTournamentTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser(username='vue-admin'))

    def get_payload(self, response, element_id):
        script = f'<script id="{element_id}" type="application/json">'
        self.assertContains(response, script)
        return json.loads(response.text.split(script, 1)[1].split('</script>', 1)[0])

    def test_checkbox_tables_and_categories(self):
        pages = [
            ('notifications-email', 'categories'),
            ('participants-speaker-eligibility', 'speaker_categories'),
            ('breakqual-edit-eligibility', 'break_categories'),
        ]
        for page, categories_key in pages:
            with self.subTest(page=page):
                response = self.client.get(self.reverse_url(page))
                self.assertEqual(self.get_payload(response, 'vue-tables-data'), response.context['tables_payload'])
                self.assertEqual(self.get_payload(response, 'vue-table-categories'), response.context[categories_key])

    def test_checkin_payloads_keep_their_page_specific_fields(self):
        response = self.client.get(self.reverse_url('admin-people-statuses'))
        people = self.get_payload(response, 'checkin-status-data')
        self.assertTrue(people['speakers'])
        self.assertTrue(people['adjudicators'])
        self.assertIsNone(people['venues'])

        response = self.client.get(self.reverse_url('admin-venues-statuses'))
        venues = self.get_payload(response, 'checkin-status-data')
        self.assertTrue(venues['venues'])
        self.assertIsNone(venues['speakers'])
        self.assertIsNone(venues['adjudicators'])
        self.assertIs(venues['teamCodes'], False)
