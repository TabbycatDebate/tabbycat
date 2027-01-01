from django.conf import settings
from django.core.cache import cache
from django.test import TestCase

from adjallocation.models import DebateAdjudicator
from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from participants.models import Adjudicator, Team
from results.models import BallotSubmission
from tournaments.models import Round, Tournament
from tournaments.utils import get_side_name
from utils.misc import reverse_round
from utils.tests import CompletedTournamentTestMixin, ConditionalTableViewTestsMixin


class ScoresheetAccessTests(CompletedTournamentTestMixin, TestCase):

    def test_speaker_scoresheet_requires_private_release(self):
        debate = Debate.objects.get(pk=12)
        speaker = debate.debateteam_set.first().team.speaker_set.first()
        speaker.url_key = 'speaker-scoresheet-key'
        speaker.save(update_fields=['url_key'])
        url = self.reverse_url('speaker-results-privateurl-scoresheet', round_seq=1, url_key=speaker.url_key)
        self.tournament.preferences['tab_release__private_ballots_released'] = False
        self.assertEqual(self.client.get(url).status_code, 403)
        self.tournament.preferences['tab_release__private_ballots_released'] = True
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_scoresheets_hide_motion_until_release(self):
        self.tournament.preferences['tab_release__ballots_released'] = True
        ballot = BallotSubmission.objects.get(debate_id=12, confirmed=True)
        adjudicator = ballot.debate.debateadjudicator_set.first().adjudicator
        adjudicator.url_key = 'adj-scoresheet-key'
        adjudicator.save(update_fields=['url_key'])
        urls = [
            self.reverse_url('results-public-scoresheet-view', pk=12),
            self.reverse_url('results-privateurl-scoresheet-view', round_seq=1, url_key=adjudicator.url_key),
        ]
        for status in [Round.MotionsStatus.NOT_RELEASED, Round.MotionsStatus.MOTIONS_RELEASED]:
            Round.objects.filter(pk=ballot.debate.round_id).update(motions_status=status)
            cache.clear()
            for url in urls:
                with self.subTest(status=status, url=url):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200)
                    if status == Round.MotionsStatus.NOT_RELEASED:
                        self.assertNotIn('motion', response.context)
                    else:
                        self.assertEqual(response.context['motion'], ballot.motion)


class PublicBallotConfirmationTests(TestCase):

    def setUp(self):
        self.tournament = Tournament.objects.create(slug='ballot-confirm')
        self.tournament.preferences['data_entry__participant_ballots'] = 'public'
        self.tournament.preferences['data_entry__disable_ballot_confirms'] = True
        self.tournament.preferences['motions__enable_motions'] = False
        self.tournament.preferences['motions__motion_vetoes_enabled'] = False
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-debate'
        self.round = Round.objects.create(
            tournament=self.tournament, seq=1, schedule_group=1, draw_status=Round.Status.RELEASED,
        )
        self.debate = Debate.objects.create(round=self.round)
        for side in (DebateSide.AFF, DebateSide.NEG):
            team = Team.objects.create(tournament=self.tournament, reference=f'Team {side}')
            DebateTeam.objects.create(debate=self.debate, team=team, side=side)
        self.chair = self.add_adjudicator('Chair', DebateAdjudicator.TYPE_CHAIR)

    def add_adjudicator(self, name, role):
        adjudicator = Adjudicator.objects.create(tournament=self.tournament, name=name)
        DebateAdjudicator.objects.create(debate=self.debate, adjudicator=adjudicator, type=role)
        return adjudicator

    def submit_ballot(self, adjudicator, winner=DebateSide.AFF):
        response = self.client.post(
            reverse_round('old-results-public-ballotset-new-pk', self.round,
                          kwargs={'adjudicator_pk': adjudicator.pk}),
            {'advancing': [winner], 'debate_result_status': Debate.STATUS_DRAFT},
        )
        if response.status_code != 302:
            form = response.context.get('form') if response.context else None
            self.assertEqual(response.status_code, 302, form.errors.as_text() if form else '')
        self.debate.refresh_from_db()

    def test_complete_ballot_is_confirmed_on_submission(self):
        self.debate.result_status = Debate.STATUS_DRAFT
        self.debate.save()

        self.submit_ballot(self.chair)

        self.assertEqual(self.debate.result_status, Debate.STATUS_CONFIRMED)
        ballot = self.debate.ballotsubmission_set.get(confirmed=True)
        self.assertIsNotNone(ballot.confirm_timestamp)

    def test_complete_ballot_stays_draft_with_manual_confirmation(self):
        self.tournament.preferences['data_entry__disable_ballot_confirms'] = False

        self.submit_ballot(self.chair)

        self.assertEqual(self.debate.result_status, Debate.STATUS_DRAFT)
        self.assertFalse(self.debate.ballotsubmission_set.get().confirmed)

    def test_individual_ballots_wait_for_every_voting_adjudicator(self):
        self.tournament.preferences['data_entry__individual_ballots'] = True
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        panellist = self.add_adjudicator('Panellist', DebateAdjudicator.TYPE_PANEL)
        self.add_adjudicator('Trainee', DebateAdjudicator.TYPE_TRAINEE)

        self.submit_ballot(self.chair)
        self.submit_ballot(self.chair, winner=DebateSide.NEG)
        self.assertEqual(self.debate.result_status, Debate.STATUS_DRAFT)
        self.assertFalse(self.debate.ballotsubmission_set.filter(confirmed=True).exists())

        self.submit_ballot(panellist)
        self.assertEqual(self.debate.result_status, Debate.STATUS_CONFIRMED)
        merged = self.debate.ballotsubmission_set.get(confirmed=True)
        self.assertEqual(merged.submitter_type, BallotSubmission.Submitter.AUTOMATION)
        self.assertFalse(merged.single_adj)
        self.assertEqual(merged.teamscorebyadj_set.count(), 4)
        self.assertEqual(merged.result.get_winner(self.chair), DebateSide.NEG)

    def test_conflicting_consensus_ballots_remain_unconfirmed(self):
        self.tournament.preferences['data_entry__individual_ballots'] = True
        panellist = self.add_adjudicator('Panellist', DebateAdjudicator.TYPE_PANEL)

        self.submit_ballot(self.chair)
        self.submit_ballot(panellist, winner=DebateSide.NEG)

        self.assertEqual(self.debate.result_status, Debate.STATUS_DRAFT)
        self.assertFalse(self.debate.ballotsubmission_set.filter(confirmed=True).exists())


class PublicResultsForRoundViewTestCase(ConditionalTableViewTestsMixin, TestCase):

    view_toggle_preference = 'public_features__public_results'
    view_name = 'results-public-round'
    round_seq = 3

    def expected_row_counts(self):
        return [self.round.debate_set.count() * 2]

    def test_view_toggle_does_not_persist_in_session(self):
        self.tournament.preferences[self.view_toggle_preference] = True
        cache.clear()
        url = self.reverse_url(self.view_name)

        for query, expected in (({'view': 'debate'}, 'debate'), ({}, 'team'),
                                ({'view': 'team'}, 'team'), ({'view': 'unknown'}, 'team')):
            with self.subTest(query=query):
                response = self.client.get(url, query)
                self.assertResponseOK(response)
                self.assertEqual(response.context['view_type'], expected)
                self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_debate_view_without_pairings(self):
        self.round.debate_set.all().delete()
        self.round.completed = False
        self.round.silent = True
        self.round.save()
        self.tournament.preferences[self.view_toggle_preference] = True
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-debate'
        self.tournament.preferences['tab_release__all_results_released'] = True

        for teams_in_debate in (2, 4):
            with self.subTest(teams_in_debate=teams_in_debate):
                self.tournament.preferences['debate_rules__teams_in_debate'] = teams_in_debate
                cache.clear()
                response = self.client.get(self.reverse_url(self.view_name), {'view': 'debate'})

                self.assertResponseOK(response)
                self.assertEqual(response.context['view_type'], 'debate')
                self.assertResponseTableRowCountsEqual(response, [0], allow_vacuous=True)
                table = self.get_table_data(response)[0]
                keys = [header['key'] for header in table['head']]
                for side in range(teams_in_debate):
                    self.assertIn(get_side_name(response.context['tournament'], side, 'abbr'), keys)

    def test_debate_view_uses_actual_sides(self):
        self.tournament.preferences[self.view_toggle_preference] = True
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-debate'
        self.tournament.preferences['debate_rules__teams_in_debate'] = 4
        self.round.debate_set.update(sides_confirmed=True)
        cache.clear()
        response = self.client.get(self.reverse_url(self.view_name), {'view': 'debate'})

        self.assertResponseOK(response)
        self.assertResponseTableRowCountsEqual(response, [self.round.debate_set.count()])
        table = self.get_table_data(response)[0]
        keys = [header['key'] for header in table['head']]
        for side in range(2):
            self.assertIn(get_side_name(response.context['tournament'], side, 'abbr'), keys)
        for side in range(2, 4):
            self.assertNotIn(get_side_name(response.context['tournament'], side, 'abbr'), keys)
