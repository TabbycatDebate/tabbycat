from datetime import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from adjallocation.models import DebateAdjudicator
from draw.models import DebateTeam
from participants.models import Adjudicator
from tournaments.models import Round, Tournament
from utils.misc import reverse_tournament


class ConcurrentRoundsInThisRoundTests(TestCase):
    """The "In This Round" card on record and private URL pages should
    describe each debate using its own round when several rounds are
    current, such as elimination rounds of different break categories."""

    fixtures = ['after_round_4.json']

    def setUp(self):
        self.tournament = Tournament.objects.get(slug='demo')
        self.tournament.round_set.filter(seq__lte=5).update(completed=True)
        self.tournament.preferences['public_features__public_record'] = True
        self.tournament.preferences['public_features__public_draw'] = 'current'

        # The ESL and Open semifinals are concurrent. The deprecated "current
        # round" (the earliest incomplete round) is the ESL semifinal.
        self.esl_sf = self.tournament.round_set.get(seq=6)
        self.open_sf = self.tournament.round_set.get(seq=7)
        self.set_start(self.esl_sf, 10)
        self.set_start(self.open_sf, 11)

        self.esl_dt, self.esl_opponent_dt = self.debate_teams(self.esl_sf)
        self.open_dt, self.open_opponent_dt = self.debate_teams(self.open_sf)
        self.esl_adj = self.allocate_adjudicator(self.esl_sf, 'ESL Chair')
        self.open_adj = self.allocate_adjudicator(self.open_sf, 'Open Chair')

    @staticmethod
    def set_start(round, hour):
        round.starts_at = timezone.make_aware(datetime(2026, 8, 15, hour, 30))
        round.save()

    @staticmethod
    def debate_teams(round):
        debate = round.debate_set.order_by('pk').first()
        return list(DebateTeam.objects.filter(debate=debate).select_related('team').order_by('side'))

    def allocate_adjudicator(self, round, name):
        adj = Adjudicator.objects.create(tournament=self.tournament, name=name, url_key=name.lower().replace(' ', '-'))
        debate = round.debate_set.order_by('pk').first()
        DebateAdjudicator.objects.create(debate=debate, adjudicator=adj, type=DebateAdjudicator.TYPE_CHAIR)
        return adj

    def release(self, *rounds, status=Round.Status.RELEASED):
        for round in rounds:
            round.draw_status = status
            round.save()

    def private_url(self, person):
        if person.url_key is None:
            person.url_key = 'key-%d' % person.pk
            person.save()
        return reverse_tournament('privateurls-person-index', self.tournament, kwargs={'url_key': person.url_key})

    def speaker_page(self, debate_team):
        return self.client.get(self.private_url(debate_team.team.speaker_set.first()))

    def assertShowsDebate(self, response, opponent_dt):  # noqa: N802
        self.assertContains(response, opponent_dt.team.short_name)
        self.assertNotContains(response, "The draw for this round hasn't yet been released.")

    def assertDrawNotReleased(self, response, opponent_dt):  # noqa: N802
        self.assertNotContains(response, opponent_dt.team.short_name)
        self.assertContains(response, "The draw for this round hasn't yet been released.")

    def test_concurrent_rounds_are_current(self):
        self.assertEqual(self.tournament.current_round, self.esl_sf)
        self.assertEqual(self.tournament.current_rounds, [self.open_sf, self.esl_sf])

    def test_private_url_shows_debates_when_all_current_draws_released(self):
        self.release(self.esl_sf, self.open_sf)

        self.assertShowsDebate(self.speaker_page(self.esl_dt), self.esl_opponent_dt)
        self.assertShowsDebate(self.speaker_page(self.open_dt), self.open_opponent_dt)

    def test_private_url_shows_debate_in_released_concurrent_round(self):
        self.release(self.open_sf)

        self.assertShowsDebate(self.speaker_page(self.open_dt), self.open_opponent_dt)
        self.assertDrawNotReleased(self.speaker_page(self.esl_dt), self.esl_opponent_dt)

    def test_private_url_shows_teams_released_draw_to_teams_only(self):
        self.release(self.esl_sf, status=Round.Status.TEAMS_RELEASED)
        self.release(self.open_sf)

        self.assertShowsDebate(self.speaker_page(self.esl_dt), self.esl_opponent_dt)
        esl_adj_page = self.client.get(self.private_url(self.esl_adj))
        self.assertDrawNotReleased(esl_adj_page, self.esl_opponent_dt)
        open_adj_page = self.client.get(self.private_url(self.open_adj))
        self.assertShowsDebate(open_adj_page, self.open_opponent_dt)

    def test_private_url_says_not_debating_when_all_draws_released(self):
        self.release(self.esl_sf, self.open_sf)
        team = self.tournament.team_set.exclude(debateteam__debate__round__in=[self.esl_sf, self.open_sf]).first()

        response = self.client.get(self.private_url(team.speaker_set.first()))

        self.assertContains(response, "You do not have a debate this round.")
        self.assertNotContains(response, "The draw for this round hasn't yet been released.")

    def test_private_url_waits_for_draw_when_no_round_is_current(self):
        # No round is current until the draws of the grand finals are created
        self.tournament.round_set.filter(seq__lte=7).update(completed=True)
        self.assertEqual(self.tournament.current_rounds, [])

        response = self.speaker_page(self.open_dt)

        self.assertContains(response, "The draw for this round hasn't yet been released.")
        self.assertNotContains(response, "You do not have a debate this round.")

    def test_round_start_time_is_from_debate_round(self):
        self.release(self.esl_sf, self.open_sf)

        response = self.speaker_page(self.open_dt)

        self.assertContains(response, "The round begins at 11:30")
        self.assertNotContains(response, "The round begins at 10:30")

    def test_heading_names_the_only_current_round(self):
        # The Open quarterfinal, which has no draw, is the earliest incomplete
        # round, but the Open semifinal is the only current round.
        open_qf = self.tournament.round_set.get(seq=5)
        open_qf.completed = False
        open_qf.save()
        self.esl_sf.completed = True
        self.esl_sf.save()
        self.release(self.open_sf)
        self.assertEqual(self.tournament.current_rounds, [self.open_sf])
        self.assertEqual(self.tournament.current_round, open_qf)

        response = self.speaker_page(self.open_dt)

        self.assertContains(response, "In This Round (%s)" % self.open_sf.name)
        self.assertNotContains(response, "In This Round (%s)" % open_qf.name)

    def test_public_team_record_shows_debate_in_released_concurrent_round(self):
        self.release(self.open_sf)

        response = self.client.get(reverse_tournament('participants-public-team-record', self.tournament,
            kwargs={'pk': self.open_dt.team.pk}))

        self.assertShowsDebate(response, self.open_opponent_dt)

    def test_public_adjudicator_record_shows_debate_in_released_concurrent_round(self):
        self.release(self.open_sf)

        response = self.client.get(reverse_tournament('participants-public-adjudicator-record', self.tournament,
            kwargs={'pk': self.open_adj.pk}))

        self.assertShowsDebate(response, self.open_opponent_dt)

    def test_admin_record_marks_unreleased_concurrent_round(self):
        self.release(self.open_sf)
        self.client.force_login(get_user_model().objects.create_user('records-admin', is_superuser=True))

        released = self.client.get(reverse_tournament('participants-adjudicator-record', self.tournament,
            kwargs={'pk': self.open_adj.pk}))
        unreleased = self.client.get(reverse_tournament('participants-adjudicator-record', self.tournament,
            kwargs={'pk': self.esl_adj.pk}))

        self.assertContains(released, 'class="list-group-item lead active"')
        self.assertNotContains(released, "(Not Released to Public)")
        self.assertNotContains(unreleased, 'class="list-group-item lead active"')
        self.assertContains(unreleased, 'class="list-group-item lead list-group-item-dark"')
        self.assertContains(unreleased, "(Not Released to Public)")
        self.assertContains(unreleased, self.esl_opponent_dt.team.short_name)
