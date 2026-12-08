import logging

from django.test import TestCase

from standings.views import SpeakerCategoryStandingsView
from tournaments.models import Tournament
from utils.tests import ConditionalTournamentViewSimpleLoadTestMixin, suppress_logs


class PublicStandingsTestMixin(ConditionalTournamentViewSimpleLoadTestMixin):
    """Suppresses standings logging output."""

    def test_view_enabled(self):
        with suppress_logs('standings.metrics', logging.INFO):
            super().test_view_enabled()


class PublicTeamStandingsViewTest(ConditionalTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'standings-public-teams-current'
    view_toggle_preference = 'public_features__public_team_standings'


class PublicTeamTabViewTest(PublicStandingsTestMixin, TestCase):
    view_name = 'standings-public-tab-team'
    view_toggle_preference = 'tab_release__team_tab_released'


class PublicSpeakerTabViewTest(PublicStandingsTestMixin, TestCase):
    view_name = 'standings-public-tab-speaker'
    view_toggle_preference = 'tab_release__speaker_tab_released'


class PublicRepliesTabViewTest(PublicStandingsTestMixin, TestCase):
    view_name = 'standings-public-tab-replies'
    view_toggle_preference = 'tab_release__replies_tab_released'


class PublicAdjudicatorTabViewTest(ConditionalTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'standings-public-adjudicators-tab'
    view_toggle_preference = 'tab_release__adjudicators_tab_released'


class PublicDiversityViewTest(ConditionalTournamentViewSimpleLoadTestMixin, TestCase):
    view_name = 'standings-public-diversity'
    view_toggle_preference = 'public_features__public_diversity'


class SpeakerCategoryStandingsViewTest(TestCase):

    def test_standings_include_only_speakers_from_the_tournament(self):
        tournament = Tournament.objects.create(slug='local')
        other_tournament = Tournament.objects.create(slug='other')
        category = tournament.speakercategory_set.create(name='Novice', slug='novice', seq=1)
        local_team = tournament.team_set.create(reference='Local team')
        local_speaker = local_team.speaker_set.create(name='Local speaker')
        other_team = other_tournament.team_set.create(reference='Other team')
        category.speaker_set.add(local_speaker, other_team.speaker_set.create(name='Other speaker'))

        view = SpeakerCategoryStandingsView(kwargs={'tournament_slug': tournament.slug}, object=category)

        self.assertQuerySetEqual(view.get_speakers(), [local_speaker], ordered=False)
