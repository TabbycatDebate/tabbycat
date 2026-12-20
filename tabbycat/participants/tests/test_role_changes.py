from django.contrib.auth import get_user_model
from django.test import TestCase

from adjallocation.models import DebateAdjudicator
from checkins.models import PersonIdentifier
from participants.models import Adjudicator, Institution, Person, Speaker
from results.models import BallotSubmission
from tournaments.models import Tournament
from users.permissions import Permission
from utils.misc import reverse_tournament


class ChangeRoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(slug='role-changes')
        cls.round = cls.tournament.round_set.create(seq=1)
        cls.institution = Institution.objects.create(name='Team university', code='TU')
        cls.conflict = Institution.objects.create(name='Another university', code='AU')
        cls.team = cls.tournament.team_set.create(reference='First team', institution=cls.institution)
        cls.adjudicator = cls.tournament.adjudicator_set.create(
            name='Changing participant', email='participant@example.com', url_key='same-private-key',
        )
        cls.identifier = PersonIdentifier.objects.create(person=cls.adjudicator, barcode='654321')
        cls.adjudicator.institution_conflicts.add(cls.conflict)
        cls.admin = get_user_model().objects.create(username='role-admin', is_superuser=True)

    def setUp(self):
        self.client.force_login(self.admin)
        self.adjudicator_url = self.url('participants-adjudicator-change-role', pk=self.adjudicator.pk)

    def url(self, name, **kwargs):
        return reverse_tournament(name, self.tournament, kwargs=kwargs)

    def test_round_trip_preserves_person_identifier_and_private_url(self):
        pk = self.adjudicator.pk
        self.adjudicator.institution_conflicts.add(self.institution)
        self.team.institution_conflicts.add(self.institution)
        self.tournament.team_set.create(reference=self.team.reference, institution=self.conflict)
        person_data = Person.objects.values().get(pk=pk)
        private_url = self.url('privateurls-person-index', url_key=self.adjudicator.url_key)
        team_record = self.url('participants-team-record', pk=self.team.pk)
        adjudicator_record = self.url('participants-adjudicator-record', pk=pk)
        speaker_url = self.url('participants-speaker-change-role', team_pk=self.team.pk, pk=pk)

        self.assertContains(self.client.get(adjudicator_record), self.adjudicator_url)
        form = self.client.get(self.adjudicator_url).context['form']
        self.assertTrue(form['transfer_institution_conflicts'].value())
        self.assertEqual([label for value, label in form.fields['team'].choices if value],
                         ['First team (Team university)', 'First team (Another university)'])

        response = self.client.post(self.adjudicator_url, {
            'team': self.team.pk, 'transfer_institution_conflicts': 'on',
        })
        self.assertRedirects(response, team_record)
        self.assertContains(self.client.get(team_record), speaker_url)
        self.assertFalse(Adjudicator.objects.filter(pk=pk).exists())
        self.assertEqual(Speaker.objects.get(pk=pk).team, self.team)
        self.assertEqual(self.client.get(private_url).context['object'].speaker.pk, pk)
        self.assertCountEqual(self.team.institution_conflicts.all(), [self.conflict, self.institution])

        self.assertRedirects(self.client.post(speaker_url), adjudicator_record)
        adjudicator = Adjudicator.objects.get(pk=pk)
        self.assertEqual(adjudicator.institution, self.institution)
        self.assertEqual(adjudicator.tournament, self.tournament)
        self.assertFalse(Speaker.objects.filter(pk=pk).exists())
        self.assertEqual(self.client.get(private_url).context['object'].adjudicator.pk, pk)
        self.assertNotIn('transfer_institution_conflicts', self.client.get(self.adjudicator_url).context['form'].fields)
        self.assertEqual(Person.objects.values().get(pk=pk), person_data)
        self.identifier.refresh_from_db()
        self.assertEqual((self.identifier.person_id, self.identifier.barcode), (pk, '654321'))

    def test_unchecked_conflict_transfer_leaves_team_conflicts_unchanged(self):
        response = self.client.post(self.adjudicator_url, {'team': self.team.pk})
        self.assertRedirects(response, self.url('participants-team-record', pk=self.team.pk))
        self.assertFalse(self.team.institution_conflicts.exists())

    def test_rejects_team_from_another_tournament(self):
        other_tournament = Tournament.objects.create(slug='other-role-changes')
        other_team = other_tournament.team_set.create(reference='Other team')

        response = self.client.post(self.adjudicator_url, {'team': other_team.pk})
        self.assertFormError(response.context['form'], 'team',
                             'Select a valid choice. That choice is not one of the available choices.')
        self.assertTrue(Adjudicator.objects.filter(pk=self.adjudicator.pk).exists())
        self.assertFalse(Speaker.objects.filter(pk=self.adjudicator.pk).exists())

    def test_blocks_adjudicator_with_debate_assignment(self):
        debate = self.round.debate_set.create()
        assignment = debate.debateadjudicator_set.create(adjudicator=self.adjudicator, type=DebateAdjudicator.TYPE_CHAIR)

        response = self.client.post(self.adjudicator_url, {
            'team': self.team.pk, 'transfer_institution_conflicts': 'on',
        })
        self.assertContains(response, 'has competition history')
        assignment.refresh_from_db()
        self.assertFalse(Speaker.objects.filter(pk=self.adjudicator.pk).exists())
        self.assertFalse(self.team.institution_conflicts.exists())

    def test_blocks_speaker_with_ballot_score(self):
        speaker = self.team.speaker_set.create(name='Scored speaker')
        debate = self.round.debate_set.create()
        debate_team = debate.debateteam_set.create(team=self.team, side=0)
        ballot = BallotSubmission.objects.create(debate=debate, submitter_type=BallotSubmission.Submitter.TABROOM)
        score = speaker.speakerscore_set.create(ballot_submission=ballot, debate_team=debate_team, score=75, position=1)

        response = self.client.post(self.url('participants-speaker-change-role', team_pk=self.team.pk, pk=speaker.pk))
        self.assertContains(response, 'has competition history')
        score.refresh_from_db()
        self.assertFalse(Adjudicator.objects.filter(pk=speaker.pk).exists())

    def test_requires_permission_for_both_roles(self):
        user = get_user_model().objects.create(username='adjudicator-editor')
        user.userpermission_set.create(tournament=self.tournament, permission=Permission.ADD_ADJUDICATORS)
        self.client.force_login(user)

        response = self.client.post(self.adjudicator_url, {'team': self.team.pk})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Speaker.objects.filter(pk=self.adjudicator.pk).exists())
