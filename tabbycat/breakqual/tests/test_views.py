import json
import logging

from django.contrib.auth import get_user_model
from django.test import TestCase

from breakqual.generator import BreakGenerator
from breakqual.models import BreakingTeam
from draw.models import Debate
from results.models import BallotSubmission, TeamScore
from utils.tests import CompletedTournamentTestMixin, ConditionalTableViewTestsMixin, suppress_logs


class BreakingTeamsViewTestMixin(ConditionalTableViewTestsMixin):
    view_name = 'breakqual-public-teams'
    view_toggle_preference = 'public_features__public_breaking_teams'

    def get_view_reverse_kwargs(self):
        kwargs = super().get_view_reverse_kwargs()
        kwargs['category'] = self.break_category_slug
        return kwargs

    def expected_row_counts(self):
        category = self.tournament.breakcategory_set.get(slug=self.break_category_slug)
        return [category.breaking_teams.count()]

    def test_view_enabled(self):
        # Suppress standings queryset info logging
        with suppress_logs('standings.metrics', logging.INFO):
            super().test_view_enabled()


class PublicOpenBreakingTeamsViewTest(BreakingTeamsViewTestMixin, TestCase):
    break_category_slug = 'open'


class PublicESLBreakingTeamsViewTest(BreakingTeamsViewTestMixin, TestCase):
    break_category_slug = 'esl'


class PublicNoviceBreakingTeamsViewTest(BreakingTeamsViewTestMixin, TestCase):
    break_category_slug = 'novice'


class AdminBreakingTeamsViewTest(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        # The preference cache outlives the test database rollback.
        preferences = self.tournament.preferences
        cache_key = preferences.get_cache_key('standings', 'team_standings_precedence')
        preferences.cache.delete(cache_key)
        self.addCleanup(preferences.cache.delete, cache_key)
        self.admin = get_user_model().objects.create(username='break_admin', is_superuser=True)
        self.client.force_login(self.admin)

    def test_remark_column_uses_form_select_cells(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        breaking_team = category.breakingteam_set.first()
        breaking_team.remark = BreakingTeam.Remark.CAPPED
        breaking_team.save()
        response = self.client.get(self.reverse_url('breakqual-teams', category=category.slug))
        self.assertResponseOK(response)

        table = response.context['tables_payload'][0]
        remark_index = [header['key'] for header in table['head']].index('edit-remark')
        cells = [row[remark_index] for row in table['data']]

        self.assertTrue(cells)
        self.assertTrue(all(cell['component'] == 'ajax-select-cell' for cell in cells))
        self.assertTrue(all(cell['noSave'] for cell in cells))
        self.assertTrue(all(cell['name'].startswith('remark_') for cell in cells))
        self.assertTrue(all('text' not in cell for cell in cells))
        selected_cell = next(cell for cell in cells if cell['name'] == f'remark_{breaking_team.team_id}')
        self.assertEqual(selected_cell['value'], BreakingTeam.Remark.CAPPED)

    def test_updating_break_preserves_withdrawal_with_reserve_in_another_category(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        team = category.breakingteam_set.get(break_rank=1).team
        other_category = self.tournament.breakcategory_set.get(slug='esl')
        other_category.breakingteam_set.update_or_create(
            team=team, defaults={'rank': 1, 'remark': BreakingTeam.Remark.RESERVE},
        )

        url = self.reverse_url('breakqual-teams', category=category.slug)
        response = self.client.post(url, {'save_update_one': '', f'remark_{team.id}': BreakingTeam.Remark.WITHDRAWN})

        self.assertRedirects(response, url, fetch_redirect_response=False)
        withdrawn_team = category.breakingteam_set.get(team=team)
        self.assertEqual(withdrawn_team.remark, BreakingTeam.Remark.WITHDRAWN)
        self.assertIsNone(withdrawn_team.break_rank)

    def test_updating_break_preserves_manual_exclusions_below_cutoff(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        category.break_size = 2
        category.reserve_size = 2
        category.save()
        BreakGenerator(category).generate()
        reserve = category.breakingteam_set.filter(remark=BreakingTeam.Remark.RESERVE).latest('rank')

        url = self.reverse_url('breakqual-teams', category=category.slug)
        field_name = f'remark_{reserve.team_id}'
        for remark in (BreakingTeam.Remark.WITHDRAWN, BreakingTeam.Remark.DISQUALIFIED,
                       BreakingTeam.Remark.LOST_COIN_TOSS, BreakingTeam.Remark.ABSENT):
            with self.subTest(remark=remark):
                response = self.client.post(url, {'save_update_one': '', field_name: remark})
                self.assertRedirects(response, url, fetch_redirect_response=False)
                reserve.refresh_from_db()
                self.assertEqual(reserve.remark, remark)
                self.assertIsNone(reserve.break_rank)
                self.assertEqual(category.breakingteam_set.filter(remark=BreakingTeam.Remark.RESERVE).count(), 2)

                response = self.client.post(url, {'save_update_all': ''})
                self.assertRedirects(response, url, fetch_redirect_response=False)
                reserve.refresh_from_db()
                self.assertEqual(reserve.remark, remark)

                response = self.client.post(url, {'save_update_one': '', field_name: ''})
                self.assertRedirects(response, url, fetch_redirect_response=False)
                reserve.refresh_from_db()
                self.assertEqual(reserve.remark, BreakingTeam.Remark.RESERVE)

    def test_lost_coin_toss_seeds_team_after_tied_winner(self):
        self.tournament.preferences['standings__team_standings_precedence'] = ['wins']
        category = self.tournament.breakcategory_set.create(
            name='Coin Toss', slug='coin-toss', seq=40, priority=40, break_size=4, is_general=False,
        )
        # Harvard 2 has four wins, Caltech 1 and Princeton 1 have three, Columbia 1 has two.
        category.team_set.add(*self.tournament.team_set.filter(pk__in=[7, 1, 11, 4]))
        BreakGenerator(category).generate()
        winner = category.breakingteam_set.get(team_id=1)
        loser = category.breakingteam_set.get(team_id=11)
        self.assertEqual((winner.rank, winner.break_rank), (2, 2))
        self.assertEqual((loser.rank, loser.break_rank), (2, 2))

        url = self.reverse_url('breakqual-teams', category=category.slug)
        remark = f'remark_{loser.team_id}'
        response = self.client.post(url, {'save_update_one': '', remark: BreakingTeam.Remark.LOST_COIN_TOSS})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        winner.refresh_from_db()
        loser.refresh_from_db()
        self.assertEqual((winner.rank, winner.break_rank), (2, 2))
        self.assertEqual((loser.rank, loser.break_rank), (2, 3))
        self.assertEqual(loser.remark, BreakingTeam.Remark.LOST_COIN_TOSS)

        category.break_size = 2
        category.save(update_fields=['break_size'])
        response = self.client.post(url, {'save_update_one': ''})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        loser.refresh_from_db()
        self.assertIsNone(loser.break_rank)
        self.assertEqual(loser.remark, BreakingTeam.Remark.LOST_COIN_TOSS)
        self.assertEqual(list(category.breakingteam_set_competing.order_by('break_rank').values_list('team_id', flat=True)), [7, 1])

        response = self.client.post(url, {'save_update_one': '', remark: ''})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        loser.refresh_from_db()
        self.assertEqual(loser.break_rank, 2)


class PublicBreakingAdjudicatorsViewTest(ConditionalTableViewTestsMixin, TestCase):
    view_name = 'breakqual-public-adjs'
    view_toggle_preference = 'public_features__public_breaking_adjs'

    def expected_row_counts(self):
        return [self.tournament.adjudicator_set.filter(breaking=True).count()]


class PublicEliminationBracketViewTest(CompletedTournamentTestMixin, TestCase):
    fixtures = ['before_oqf_ssf.json']

    def setUp(self):
        super().setUp()
        self.tournament.preferences['public_features__public_results'] = True
        self.tournament.preferences['public_features__public_breaking_teams'] = True

        self.round = self.tournament.round_set.get(abbreviation='OQF')
        self.debate = self.round.debate_set.order_by('room_rank').first()
        self.debate.result_status = Debate.STATUS_CONFIRMED
        self.debate.save()

        ballot = BallotSubmission.objects.create(debate=self.debate, confirmed=True)
        for index, debate_team in enumerate(self.debate.debateteam_set.order_by('side')):
            TeamScore.objects.create(
                ballot_submission=ballot,
                debate_team=debate_team,
                win=index == 0,
            )

    def get_bracket_data(self):
        response = self.get_response('breakqual-public-bracket', category='open')
        self.assertResponseOK(response)
        script = '<script id="elimination-bracket-data" type="application/json">'
        self.assertContains(response, script)
        return json.loads(response.text.split(script, 1)[1].split('</script>', 1)[0])

    def get_oqf_data(self):
        return next(round_data for round_data in self.get_bracket_data()['rounds'] if round_data['seq'] == self.round.seq)

    def test_unreleased_silent_round_is_hidden(self):
        self.assertIsNone(self.get_oqf_data()['pairings'])

    def test_all_results_released_shows_teams_and_results(self):
        self.tournament.preferences['tab_release__all_results_released'] = True

        round_data = self.get_oqf_data()
        pairing = next(pairing for pairing in round_data['pairings'] if pairing['room_rank'] == self.debate.room_rank)

        self.assertEqual(len(pairing['teams']), self.debate.debateteam_set.count())
        self.assertEqual([team['advancing'] for team in pairing['teams']], [True, False])
