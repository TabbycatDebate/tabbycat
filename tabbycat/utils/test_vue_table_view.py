import json

from django.conf import settings
from django.template.loader import render_to_string
from django.test import override_settings, RequestFactory, SimpleTestCase

from utils.tables import BaseTableBuilder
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
