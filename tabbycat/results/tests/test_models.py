from django.db import IntegrityError, transaction
from django.forms import modelform_factory
from django.test import TestCase

from draw.models import Debate
from results.models import BallotSubmission
from tournaments.models import Round, Tournament


class BallotConfirmationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tournament = Tournament.objects.create(name='Ballot confirmation', slug='ballot-confirmation')
        round = Round.objects.create(tournament=tournament, seq=1, name='Round 1', abbreviation='R1')
        cls.debate = Debate.objects.create(round=round)
        cls.original = BallotSubmission.objects.create(
            debate=cls.debate, confirmed=True, submitter_type=BallotSubmission.Submitter.AUTOMATION,
        )
        cls.replacement = BallotSubmission.objects.create(
            debate=cls.debate, submitter_type=BallotSubmission.Submitter.AUTOMATION,
        )

    def test_model_form_can_replace_confirmation(self):
        form_class = modelform_factory(BallotSubmission, fields=['debate', 'submitter_type', 'confirmed'])
        form = form_class(instance=self.replacement, data={
            'debate': self.debate.pk,
            'submitter_type': self.replacement.submitter_type,
            'confirmed': True,
        })
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(self.debate.confirmed_ballot, self.replacement)

    def test_database_rejects_a_second_confirmation(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            BallotSubmission.objects.filter(pk=self.replacement.pk).update(confirmed=True)
        self.assertEqual(self.debate.confirmed_ballot, self.original)

    def test_failed_replacement_preserves_confirmation(self):
        self.replacement.confirmed = True
        self.replacement.version = self.original.version
        with self.assertRaises(IntegrityError):
            self.replacement.save()
        self.assertEqual(self.debate.confirmed_ballot, self.original)
