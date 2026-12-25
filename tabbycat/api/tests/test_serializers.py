import logging
import zoneinfo
from datetime import date, datetime, time

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from rest_framework.test import APIClient, APITestCase

from adjallocation.models import DebateAdjudicator
from adjfeedback.models import AdjudicatorFeedback, AdjudicatorFeedbackQuestion
from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from motions.models import Motion, RoundMotion
from options.presets import CanadianParliamentaryPreferences
from participants.models import Adjudicator, Speaker, Team
from results.models import BallotSubmission, ScoreCriterion
from tournaments.models import Round, Tournament
from utils.misc import reverse_round, reverse_tournament
from utils.tests import CompletedTournamentTestMixin, V1_ROOT_URL

User = get_user_model()
tz = zoneinfo.ZoneInfo('Australia/Melbourne')


class TournamentSerializerTests(CompletedTournamentTestMixin, APITestCase):

    def test_base(self):
        tournament_url = V1_ROOT_URL + "/tournaments/" + self.tournament.slug

        expected = {
            "id": self.tournament.id,
            "url": tournament_url,
            "current_rounds": [
                tournament_url + "/rounds/4",
            ],
            "_links": {
                "rounds": tournament_url + "/rounds",
                "break_categories": tournament_url + "/break-categories",
                "speaker_categories": tournament_url + "/speaker-categories",
                "institutions": tournament_url + "/institutions",
                "teams": tournament_url + "/teams",
                "adjudicators": tournament_url + "/adjudicators",
                "speakers": tournament_url + "/speakers",
                "venues": tournament_url + "/venues",
                "venue_categories": tournament_url + "/venue-categories",
                "motions": tournament_url + "/motions",
                "feedback": tournament_url + "/feedback",
                "feedback_questions": tournament_url + "/feedback-questions",
                "preferences": tournament_url + "/preferences",
                "schedule_events": tournament_url + "/schedule-events",
                "action_log": tournament_url + "/action-log",
            },
            "name": self.tournament.name,
            "short_name": self.tournament.short_name,
            "seq": self.tournament.seq,
            "slug": self.tournament.slug,
            "active": self.tournament.active,
        }

        response = self.client.get(self.reverse_url('api:tournament-detail'))
        self.assertEqual(response.data, expected)


class RoundSerializerTests(CompletedTournamentTestMixin, APITestCase):

    def test_base(self):
        round = self.tournament.round_set.first()
        round_url = V1_ROOT_URL + "/tournaments/" + self.tournament.slug + "/rounds/1"

        expected = {
            "id": round.id,
            "url": round_url,
            "break_category": None,
            "starts_at": None,
            "_links": {
                "pairing": round_url + "/pairings",
                "availabilities": round_url + "/availabilities",
                "preformed_panels": round_url + "/preformed-panels",
                "side_allocations": round_url + "/side-allocations",
            },
            "seq": 1,
            "completed": True,
            "name": "Round 1",
            "abbreviation": "R1",
            "stage": "P",
            "draw_type": "R",
            "draw_status": "R",
            "silent": False,
            "motions_released": False,
            "motions_status": "N",
            "weight": 1,
            "schedule_group": 1,
        }

        self.round_seq = 1
        response = self.client.get(self.reverse_url('api:round-detail'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, expected)

    def test_exclude_motions_if_list(self):
        response = self.client.get(reverse_tournament('api:round-list', self.tournament))
        self.assertIsNone(response.data[0].get('motions'))

    def test_include_motions_if_released(self):
        round = self.tournament.round_set.first()
        round.motions_status = Round.MotionsStatus.MOTIONS_RELEASED
        round.save()

        response = self.client.get(reverse_round('api:round-detail', self.tournament.round_set.first()))
        self.assertEqual(len(response.data.get('motions')), 3)

    def test_exclude_feedback_weight_public(self):
        response = self.client.get(reverse_tournament('api:round-list', self.tournament))
        self.assertIsNone(response.data[0].get('feedback_weight'))

    def test_include_feedback_weight_admin(self):
        self.client.login(username="admin", password="admin")
        response = self.client.get(reverse_tournament('api:round-list', self.tournament))
        self.assertIsNotNone(response.data[0].get('feedback_weight'))

    def test_seq_validation(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        response = client.post(reverse_tournament('api:round-list', self.tournament), {
            'motions': [],
            'seq': 1,
            'name': 'Round 1',
            'abbreviation': 'R1',
            'draw_type': 'R',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['seq'][0], 'Object with same value exists in the tournament')

    def test_break_category_validation(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        round = self.tournament.round_set.filter(stage=Round.Stage.ELIMINATION).first()
        response = client.patch(reverse_round('api:round-detail', round), {
            'break_category': None,
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['non_field_errors'][0], 'Rounds are elimination iff they have a break category.')

    def test_can_create_round(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        self.tournament.round_set.get(seq=5).delete()
        response = client.post(reverse_tournament('api:round-list', self.tournament), {
            'motions': [{
                'text': 'THW test code',
                'reference': 'Test',
                'seq': 1,
            }],
            'seq': 5,
            'name': 'Round 5',
            'abbreviation': 'R5',
            'draw_type': 'P',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data['motions']), 1)

    def test_can_update_round_motion(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        round = self.tournament.round_set.get(seq=5)
        round.roundmotion_set.all().delete()
        motion = round.prev.motion_set.first()
        response = client.patch(reverse_round('api:round-detail', round), {
            'motions': [
                {
                    'pk': motion.id,
                    'text': motion.text,
                    'reference': 'Test',
                },
                {
                    'text': 'THW write tests',
                    'reference': 'Unit Test',
                },
            ],
            'name': 'Round Five',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['name'], 'Round Five')

    def test_can_give_start_datetime(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        self.tournament.round_set.get(seq=5).delete()
        response = client.post(reverse_tournament('api:round-list', self.tournament), {
            'motions': [],
            'seq': 5,
            'name': 'Round 5',
            'abbreviation': 'R5',
            'draw_type': 'P',
            'starts_at': '2023-11-18T00:00:00Z',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(datetime.fromisoformat(response.data['starts_at']), datetime(2023, 11, 18, 11, 0, 0, tzinfo=tz))

    def test_can_give_start_time(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        self.tournament.round_set.get(seq=5).delete()
        response = client.post(reverse_tournament('api:round-list', self.tournament), {
            'motions': [],
            'seq': 5,
            'name': 'Round 5',
            'abbreviation': 'R5',
            'draw_type': 'P',
            'starts_at': '00:00:00',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(datetime.fromisoformat(response.data['starts_at']), datetime.combine(date.today(), time(0, 0, 0, tzinfo=tz)))


class MotionSerializerTests(CompletedTournamentTestMixin, APITestCase):

    def test_create_motion_with_round(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        response = client.post(reverse_tournament('api:motion-list', self.tournament), {
            'text': 'This House would straighten all bananas',
            'reference': 'Bananas',
            'info_slide': 'Get bent',
            'rounds': [{'seq': 4, 'round': 'http://testserver/api/v1/tournaments/demo/rounds/1'}],
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data['rounds']), 1)


class AdjudicatorSerializerTests(CompletedTournamentTestMixin, APITestCase):

    def test_create_adj_null_institution(self):
        client = APIClient()
        client.login(username="admin", password="admin")
        response = client.post(reverse_tournament('api:adjudicator-list', self.tournament), {
            "name": "string",
            "gender": "M",
            "email": "user@example.com",
            "phone": "string",
            "anonymous": True,
            "pronoun": "string",
            "institution": None,
            "base_score": 0,
            "breaking": False,
            "trainee": False,
            "independent": True,
            "adj_core": False,
            "institution_conflicts": [],
            "team_conflicts": [],
            "adjudicator_conflicts": [],
            "url_key": "laZzBPo6FsGEr12VtB8LSHM8",
        })
        self.assertEqual(response.status_code, 201)

    def test_create_adj_without_conflicts(self):
        self.client.login(username="admin", password="admin")
        response = self.client.post(reverse_tournament('api:adjudicator-list', self.tournament), {
            'name': 'No conflicts',
            'institution': None,
        })
        self.assertEqual(response.status_code, 201, response.data)
        for field in ('institution_conflicts', 'team_conflicts', 'adjudicator_conflicts'):
            self.assertEqual(response.data[field], [])


class SpeakerSerializerTests(CompletedTournamentTestMixin, APITestCase):

    def test_create_speaker_without_categories(self):
        self.client.login(username="admin", password="admin")
        response = self.client.post(reverse_tournament('api:speaker-list', self.tournament), {
            'name': 'No categories',
            'team': reverse_tournament('api:team-detail', self.tournament,
                                       kwargs={'pk': self.tournament.team_set.first().pk}),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['categories'], [])


class PrivateUrlUpdateTests(CompletedTournamentTestMixin, APITestCase):

    def test_clear_private_urls(self):
        self.client.login(username="admin", password="admin")
        participants = (
            (Speaker.objects.filter(team__tournament=self.tournament), 'api:speaker-detail'),
            (Adjudicator.objects.filter(tournament=self.tournament), 'api:adjudicator-detail'),
        )
        for queryset, endpoint in participants:
            people = list(queryset.order_by('pk')[:2])
            self.assertEqual(len(people), 2)
            for person in people:
                person.url_key = f'private-{person.pk}'
                person.save()
                url = reverse_tournament(endpoint, self.tournament, kwargs={'pk': person.pk})
                with self.subTest(model=type(person).__name__, person=person.pk):
                    response = self.client.patch(url, {'name': person.name})
                    self.assertEqual(response.status_code, 200, response.data)
                    person.refresh_from_db()
                    self.assertEqual(person.url_key, f'private-{person.pk}')
                    response = self.client.patch(url, {'url_key': ''})
                    self.assertEqual(response.status_code, 200, response.data)
                    person.refresh_from_db()
                    self.assertIsNone(person.url_key)

    def test_list_and_generate_legacy_empty_key(self):
        self.client.login(username="admin", password="admin")
        speaker = Speaker.objects.first()
        speaker.url_key = ''
        speaker.save()
        other = Speaker.objects.exclude(pk=speaker.pk).first()
        other.url_key = 'keep-this-private-key'
        other.save()
        response = self.client.get(reverse_tournament('privateurls-list', self.tournament))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse_tournament('privateurls-generate', self.tournament))
        self.assertEqual(response.status_code, 302)
        speaker.refresh_from_db()
        self.assertTrue(speaker.url_key)
        other.refresh_from_db()
        self.assertEqual(other.url_key, 'keep-this-private-key')


class VenueSerializerTests(CompletedTournamentTestMixin, APITestCase):

    def test_create_room_without_categories(self):
        self.client.login(username="admin", password="admin")
        response = self.client.post(reverse_tournament('api:venue-list', self.tournament), {
            'name': 'Uncategorised room',
            'priority': 10,
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['categories'], [])

    def test_create_room_category_without_venues(self):
        self.client.login(username="admin", password="admin")
        response = self.client.post(reverse_tournament('api:venuecategory-list', self.tournament), {
            'name': 'Empty room category',
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['venues'], [])


class BallotSerializerTests(APITestCase):

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.user = User.objects.create_superuser(username='admin1', password='admin', is_active=True)
        self.tournament = Tournament.objects.create(slug='apitest')
        self.round = Round.objects.create(seq=1, schedule_group=1, tournament=self.tournament)
        self.debate = Debate.objects.create(round=self.round)

        CanadianParliamentaryPreferences.save(self.tournament)

        self.t1 = Team.objects.create(tournament=self.tournament, reference='A')
        self.s1 = Speaker.objects.create(name='1', team=self.t1)
        self.s2 = Speaker.objects.create(name='2', team=self.t1)

        self.t2 = Team.objects.create(tournament=self.tournament, reference='B')
        self.s3 = Speaker.objects.create(name='3', team=self.t2)
        self.s4 = Speaker.objects.create(name='4', team=self.t2)

        self.t3 = Team.objects.create(tournament=self.tournament, reference='C')

        self.a1 = Adjudicator.objects.create(name='A1', tournament=self.tournament)
        self.a2 = Adjudicator.objects.create(name='A2', tournament=self.tournament)
        self.a3 = Adjudicator.objects.create(name='A3', tournament=self.tournament)

        DebateTeam.objects.bulk_create([
            DebateTeam(side=side, team=team, debate=self.debate) for side, team in zip([DebateSide.AFF, DebateSide.NEG], [self.t1, self.t2])
        ])
        DebateAdjudicator.objects.bulk_create([
            DebateAdjudicator(adjudicator=self.a1, debate=self.debate, type='C'), DebateAdjudicator(adjudicator=self.a2, debate=self.debate, type='P'),
        ])

        self.m1 = Motion.objects.create(tournament=self.tournament)
        self.m2 = Motion.objects.create(tournament=self.tournament)
        self.m3 = Motion.objects.create(tournament=self.tournament)
        RoundMotion.objects.bulk_create([RoundMotion(seq=i, motion=motion, round=self.round) for i, motion in enumerate([self.m1, self.m2])])

    def tearDown(self):
        self.debate.delete()
        self.tournament.actionlogentry_set.all().delete()
        self.tournament.delete()
        self.user.delete()
        logging.disable(logging.NOTSET)

    def test_can_create_consensus_ballot_scores_with_ghost(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'speeches': [
                                {
                                    'ghost': True,
                                    'score': 80,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 80,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                },
                            ],
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'speeches': [
                                {
                                    'ghost': False,
                                    'score': 79,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 79,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                },
                            ],
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['result']['sheets'][0]['teams'][0]['speeches'][0]['ghost'])

    def test_rejects_reply_criterion_on_substantive_speech(self):
        self.tournament.preferences['debate_rules__reply_scores_enabled'] = True
        criterion = ScoreCriterion.objects.create(
            tournament=self.tournament,
            seq=1,
            name='Reply',
            speech_type=ScoreCriterion.SpeechType.REPLY,
            weight=1,
            min_score=0,
            max_score=50,
            step=0.5,
        )

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'speeches': [
                                {
                                    'ghost': False,
                                    'score': 80,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                    'criteria': [{
                                        'criterion': reverse_tournament('api:score-criteria-detail', self.tournament, kwargs={'pk': criterion.pk}),
                                        'score': 40,
                                    }],
                                },
                                {
                                    'ghost': False,
                                    'score': 80,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 40,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                },
                            ],
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'speeches': [
                                {
                                    'ghost': False,
                                    'score': 79,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 79,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 39,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                },
                            ],
                        },
                    ],
                }],
            },
        })

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            str(response.data['result']['sheets'][0]['teams'][0]['speeches'][0]),
            'Score criterion Reply does not apply to speech position 1.',
        )

    def test_can_create_voting_ballot_scores(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                    },
                                ],
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                    },
                                ],
                            },
                        ],
                    },
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                    },
                                ],
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                    },
                                ],
                            },
                        ],
                    },
                ],
            },
        })
        self.assertEqual(response.status_code, 201)

    def test_can_create_consensus_ballot_winner(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 201)

    def submit_winner_for_auto_confirmation(self, adjudicator=None):
        sheet = {'teams': [
            {'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': team.pk}),
             'win': team == self.t1}
            for team in (self.t1, self.t2)
        ]}
        headers = {'Authorization': f'Key {adjudicator.url_key}'} if adjudicator else {}
        response = self.client.post(
            reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}),
            {'result': {'sheets': [sheet]}},
            headers=headers,
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.debate.refresh_from_db()
        return response.data

    def test_complete_public_ballot_auto_confirms_debate(self):
        self.tournament.preferences['data_entry__participant_ballots'] = 'public'
        self.tournament.preferences['data_entry__disable_ballot_confirms'] = True
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        ballot = self.submit_winner_for_auto_confirmation()

        self.assertTrue(ballot['confirmed'])
        self.assertEqual(self.debate.result_status, Debate.STATUS_CONFIRMED)

    def test_complete_tabroom_ballot_auto_confirms_with_individual_ballots_enabled(self):
        self.tournament.preferences['data_entry__disable_ballot_confirms'] = True
        self.tournament.preferences['data_entry__individual_ballots'] = True
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        self.client.force_authenticate(user=self.user)

        ballot = self.submit_winner_for_auto_confirmation()

        self.assertTrue(ballot['confirmed'])
        self.assertFalse(ballot['single_adj'])
        self.assertEqual(self.debate.result_status, Debate.STATUS_CONFIRMED)

    def test_individual_api_ballots_auto_merge(self):
        self.tournament.preferences['data_entry__participant_ballots'] = 'private-urls'
        self.tournament.preferences['data_entry__disable_ballot_confirms'] = True
        self.tournament.preferences['data_entry__individual_ballots'] = True
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        for adjudicator in (self.a1, self.a2):
            adjudicator.url_key = f'adj-{adjudicator.pk}'
            adjudicator.save()

        self.assertFalse(self.submit_winner_for_auto_confirmation(self.a1)['confirmed'])
        self.assertEqual(self.debate.result_status, Debate.STATUS_DRAFT)
        self.assertFalse(self.submit_winner_for_auto_confirmation(self.a2)['confirmed'])

        self.assertEqual(self.debate.result_status, Debate.STATUS_CONFIRMED)
        merged = self.debate.ballotsubmission_set.get(confirmed=True)
        self.assertEqual(merged.submitter_type, BallotSubmission.Submitter.AUTOMATION)
        self.assertEqual(merged.teamscorebyadj_set.count(), 4)

    def test_can_create_voting_ballot_winner(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': True,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': False,
                            },
                        ],
                    },
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': False,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': True,
                            },
                        ],
                    },
                ],
            },
        })
        self.assertEqual(response.status_code, 201)

    def test_voting_motion_vetos(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        self.tournament.preferences['motions__motion_vetoes_enabled'] = True

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
            'vetos': [
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                    'motion': reverse_tournament('api:motion-detail', self.tournament, kwargs={'pk': self.m1.pk}),
                },
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                    'motion': reverse_tournament('api:motion-detail', self.tournament, kwargs={'pk': self.m2.pk}),
                },
            ],
        })
        self.assertEqual(response.status_code, 201)

    def test_single_adj_ballot(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 201)

    def test_team_not_in_debate(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t3.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']['sheets'][0]['teams'][0]), 'Inconsistent team')

    def test_team_not_in_correct_side(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']['sheets'][0]['teams'][0]), 'Inconsistent team')

    def test_team_not_in_debate_veto(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        self.tournament.preferences['motions__motion_vetoes_enabled'] = True

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
            'vetos': [
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t3.pk}),
                    'motion': reverse_tournament('api:motion-detail', self.tournament, kwargs={'pk': self.m1.pk}),
                },
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                    'motion': reverse_tournament('api:motion-detail', self.tournament, kwargs={'pk': self.m2.pk}),
                },
            ],
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data[0]), 'Team is not in debate')

    def test_adj_not_in_debate(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a3.pk}),
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']['sheets'][0]['adjudicator'][0]), 'Adjudicator must be in debate')

    def test_null_adj(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-debate'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'adjudicator': None,
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 201)

    def test_single_adj_many_ballots_fail(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'single_adj': True,
            'result': {
                'sheets': [
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': True,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': False,
                            },
                        ],
                    },
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': False,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': True,
                            },
                        ],
                    },
                ],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['single_adj']), 'Single-adjudicator ballots can only have one scoresheet')

    def test_incomplete_ballots_fail(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'
        DebateAdjudicator.objects.create(adjudicator=self.a3, type=DebateAdjudicator.TYPE_PANEL, debate=self.debate)

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': True,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': False,
                            },
                        ],
                    },
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': False,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': True,
                            },
                        ],
                    },
                ],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']), 'Voting ballots must either have one scoresheet or ballots from all voting adjudicators')

    def test_many_ballots_consensus_fail(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': True,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': False,
                            },
                        ],
                    },
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'win': False,
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'win': True,
                            },
                        ],
                    },
                ],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']), 'Consensus ballots can only have one scoresheet')

    def test_inconsistent_speaker_order(self):
        self.tournament.preferences['debate_rules__ballots_per_debate_prelim'] = 'per-adj'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                    },
                                ],
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                    },
                                ],
                            },
                        ],
                    },
                    {
                        'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                        'teams': [
                            {
                                'side': 'aff',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 79,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                    },
                                ],
                            },
                            {
                                'side': 'neg',
                                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                                'speeches': [
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                    },
                                    {
                                        'ghost': False,
                                        'score': 80,
                                        'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                    },
                                ],
                            },
                        ],
                    },
                ],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']['non_field_errors'][0]), 'Inconsistant speaker order')

    def test_speaks_without_scores(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                            'score': 1,
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                            'score': 0,
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']['sheets'][0]['teams'][0]['non_field_errors'][0]), 'Speeches are required to assign scores.')

    def test_inconsistent_speaks(self):
        self.tournament.preferences['debate_rules__speakers_in_ballots'] = 'never'

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:ballot-list', self.round, kwargs={'debate_pk': self.debate.pk}), {
            'result': {
                'sheets': [{
                    'teams': [
                        {
                            'side': 'aff',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                            'win': True,
                            'score': 1,
                            'speeches': [
                                {
                                    'ghost': False,
                                    'score': 80,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s1.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 80,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s2.pk}),
                                },
                            ],
                        },
                        {
                            'side': 'neg',
                            'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                            'win': False,
                            'score': 0,
                            'speeches': [
                                {
                                    'ghost': False,
                                    'score': 79,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s3.pk}),
                                },
                                {
                                    'ghost': False,
                                    'score': 79,
                                    'speaker': reverse_tournament('api:speaker-detail', self.tournament, kwargs={'pk': self.s4.pk}),
                                },
                            ],
                        },
                    ],
                }],
            },
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['result']['sheets'][0]['teams'][0]['non_field_errors'][0]), 'Score must be the sum of speech scores.')


class PairingSerializerTests(APITestCase):

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.user = User.objects.create_superuser(username='admin1', password='admin', is_active=True)
        self.tournament = Tournament.objects.create(slug='apitest')
        self.round = Round.objects.create(seq=1, schedule_group=1, tournament=self.tournament)

        CanadianParliamentaryPreferences.save(self.tournament)

        self.t1 = Team.objects.create(tournament=self.tournament, reference='A')
        self.t2 = Team.objects.create(tournament=self.tournament, reference='B')
        self.t3 = Team.objects.create(tournament=self.tournament, reference='C')

        self.a1 = Adjudicator.objects.create(name='A1', tournament=self.tournament)
        self.a2 = Adjudicator.objects.create(name='A2', tournament=self.tournament)
        self.a3 = Adjudicator.objects.create(name='A3', tournament=self.tournament)

    def tearDown(self):
        self.round.debate_set.all().delete()
        self.tournament.actionlogentry_set.all().delete()
        self.tournament.delete()
        self.user.delete()
        logging.disable(logging.NOTSET)

    def test_can_create_pairing_no_sides(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:pairing-list', self.round), {
            'teams': [
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                },
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                },
            ],
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual([dt.team for dt in self.round.debate_set.prefetch_related('debateteam_set__team').first().debateteam_set.order_by('side')], [self.t1, self.t2])

    def test_can_create_and_update_pairing_flags(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:pairing-list', self.round), {
            'flags': ['max_swapped'],
            'teams': [
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                    'flags': ['1u1d_hist'],
                },
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                },
            ],
        })
        self.assertEqual(response.status_code, 201, response.data)
        debate = self.round.debate_set.first()
        self.assertEqual(debate.flags, ['max_swapped'])
        self.assertEqual(debate.debateteam_set.get(side=0).flags, ['1u1d_hist'])

        response = client.patch(reverse_round('api:pairing-detail', self.round, kwargs={'debate_pk': debate.pk}), {
            'flags': ['bub_up_hist'],
            'teams': [{
                'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                'side': 'aff',
                'flags': ['1u1d_inst'],
            }],
        })
        self.assertEqual(response.status_code, 200, response.data)
        debate.refresh_from_db()
        self.assertEqual(debate.flags, ['bub_up_hist'])
        self.assertEqual(debate.debateteam_set.get(side=0).flags, ['1u1d_inst'])

    def test_can_create_pairing_sides_precedence(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:pairing-list', self.round), {
            'teams': [
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                    'side': 'neg',
                },
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                    'side': 'aff',
                },
            ],
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual([dt.team for dt in self.round.debate_set.prefetch_related('debateteam_set__team').first().debateteam_set.order_by('side')], [self.t1, self.t2])

    def test_can_create_pairing_adjudicators(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(reverse_round('api:pairing-list', self.round), {
            'teams': [
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
                },
                {
                    'team': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t2.pk}),
                },
            ],
            'adjudicators': {
                'chair': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
                'panellists': [
                    reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a2.pk}),
                    reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a3.pk}),
                ],
                'trainees': [],
            },
        })
        self.assertEqual(response.status_code, 201)


class FeedbackSerializerTests(APITestCase):

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.user = User.objects.create_superuser(username='admin1', password='admin', is_active=True)
        self.tournament = Tournament.objects.create(slug='apitest')
        self.round = Round.objects.create(seq=1, schedule_group=1, tournament=self.tournament)

        CanadianParliamentaryPreferences.save(self.tournament)

        self.t1 = Team.objects.create(tournament=self.tournament, reference='A')
        self.t2 = Team.objects.create(tournament=self.tournament, reference='B')

        self.a1 = Adjudicator.objects.create(name='A1', tournament=self.tournament)
        self.a2 = Adjudicator.objects.create(name='A2', tournament=self.tournament)
        self.a3 = Adjudicator.objects.create(name='A3', tournament=self.tournament)

        self.debate = Debate.objects.create(round=self.round)
        for i, team in enumerate([self.t1, self.t2]):
            DebateTeam.objects.create(debate=self.debate, team=team, side=i)

        DebateAdjudicator.objects.create(debate=self.debate, adjudicator=self.a1, type=DebateAdjudicator.TYPE_CHAIR)
        DebateAdjudicator.objects.create(debate=self.debate, adjudicator=self.a2, type=DebateAdjudicator.TYPE_PANEL)
        DebateAdjudicator.objects.create(debate=self.debate, adjudicator=self.a3, type=DebateAdjudicator.TYPE_TRAINEE)

    def tearDown(self):
        self.round.debate_set.all().delete()
        self.tournament.actionlogentry_set.all().delete()
        self.tournament.delete()
        self.user.delete()
        logging.disable(logging.NOTSET)

    def test_team_missing_required_question(self):
        AdjudicatorFeedbackQuestion.objects.create(
            tournament=self.tournament,
            from_adj=True, from_team=True,
            reference='TestQ', for_content_type=ContentType.objects.get_for_model(AdjudicatorFeedback),
            seq=1, text='TestQ',
            name='TestQ',
            answer_type=AdjudicatorFeedbackQuestion.AnswerType.LONGTEXT,
            required=True,
        )

        self.tournament.preferences['data_entry__participant_feedback'] = 'private-urls'
        speaker = Speaker.objects.create(name='Test Speaker', team=self.t1, url_key='test-key')
        response = self.client.post(reverse_tournament('api:feedback-list', self.tournament), {
            'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
            'source': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
            'debate': reverse_round('api:pairing-detail', self.round, kwargs={'debate_pk': self.debate.pk}),
            'answers': [],
            'score': 10,
        }, HTTP_AUTHORIZATION=f'Key {speaker.url_key}')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['non_field_errors'][0], 'Answer to required question is missing')

    def test_team_question_wrong_type(self):
        question = AdjudicatorFeedbackQuestion.objects.create(
            tournament=self.tournament,
            from_adj=True, from_team=True,
            reference='TestQ', for_content_type=ContentType.objects.get_for_model(AdjudicatorFeedback),
            seq=1, text='TestQ',
            name='TestQ',
            answer_type=AdjudicatorFeedbackQuestion.AnswerType.INTEGER_TEXTBOX,
            required=True,
        )

        self.client.login(username="admin1", password="admin")
        response = self.client.post(reverse_tournament('api:feedback-list', self.tournament), {
            'adjudicator': reverse_tournament('api:adjudicator-detail', self.tournament, kwargs={'pk': self.a1.pk}),
            'source': reverse_tournament('api:team-detail', self.tournament, kwargs={'pk': self.t1.pk}),
            'debate': reverse_round('api:pairing-detail', self.round, kwargs={'debate_pk': self.debate.pk}),
            'answers': [{
                'question': reverse_tournament('api:feedbackquestion-detail', self.tournament, kwargs={'pk': question.pk}),
                'answer': 'Awesome!',
            }],
            'score': 10,
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['answers'][0]['answer'][0], 'The answer must be of type int')
