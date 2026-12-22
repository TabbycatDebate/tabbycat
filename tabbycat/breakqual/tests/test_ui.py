from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from selenium.webdriver.support.ui import Select

from breakqual.models import BreakingTeam
from participants.models import Institution
from utils.tests import SeleniumTournamentTestCase


class UnfocusedSubmitButtonTests(SeleniumTournamentTestCase):
    def setUp(self):
        super().setUp()
        admin = get_user_model().objects.create(username='submit_admin', is_superuser=True)
        self.client.force_login(admin)
        self.selenium.get(self.live_server_url + reverse('login'))
        name = settings.SESSION_COOKIE_NAME
        self.selenium.add_cookie({'name': name, 'value': self.client.cookies[name].value})

    def submit_without_focusing_button(self, name):
        button = self.selenium.find_element_by_name(name)
        self.selenium.execute_script("""
            const button = arguments[0];
            button.blur();
            button.form.requestSubmit(button);
        """, button)

    def test_break_update_preserves_the_unfocused_buttons_action(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        team = category.breakingteam_set.get(break_rank=1)
        self.selenium.get(self.live_server_url + self.reverse_url('breakqual-teams', category=category.slug))
        Select(self.selenium.find_element_by_name(f'remark_{team.team_id}')).select_by_value(BreakingTeam.Remark.WITHDRAWN)

        self.submit_without_focusing_button('save_update_one')

        self.selenium.find_element_by_css_selector('#messages-container .alert-success')
        team.refresh_from_db()
        self.assertEqual(team.remark, BreakingTeam.Remark.WITHDRAWN)
        self.assertIsNone(team.break_rank)

    def test_import_previous_step_preserves_the_unfocused_buttons_action(self):
        url = self.reverse_url('importer-simple-institutions')
        self.selenium.get(self.live_server_url + url)
        raw_input = 'Regression Test Institution,RTI'
        self.selenium.find_element_by_css_selector('textarea[name$="-institutions_raw"]').send_keys(raw_input)
        self.selenium.find_element_by_name('continue').click()

        self.submit_without_focusing_button('wizard_goto_step')

        field = self.selenium.find_element_by_css_selector('textarea[name$="-institutions_raw"]')
        self.assertEqual(field.get_attribute('value'), raw_input)
        self.assertFalse(Institution.objects.filter(code='RTI').exists())
