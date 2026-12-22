from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from adjfeedback.models import AdjudicatorFeedback, AdjudicatorFeedbackQuestion
from draw.models import Debate, DebateTeam
from participants.models import Adjudicator, Coach, Institution, Speaker, Team, TournamentInstitution
from registration.models import Answer, Question
from tournaments.models import Round, Tournament


class AnswerInlineQueryTests(TestCase):
    def test_question_dropdown_queries_stay_flat(self):
        self.client.force_login(get_user_model().objects.create_superuser('answer-admin'))
        tournament = Tournament.objects.create(slug='answers')
        institution = Institution.objects.create(name='Institution', code='INST')
        registration = TournamentInstitution.objects.create(tournament=tournament, institution=institution)
        team = Team.objects.create(tournament=tournament, institution=institution, reference='Team')
        adjudicator = Adjudicator.objects.create(tournament=tournament, name='Judge')
        round = Round.objects.create(tournament=tournament, seq=1)
        source = DebateTeam.objects.create(debate=Debate.objects.create(round=round), team=team, side=0)
        feedback = AdjudicatorFeedback.objects.create(
            adjudicator=adjudicator, source_team=source, score=3, submitter_type=AdjudicatorFeedback.Submitter.PUBLIC,
        )
        subjects = [
            registration, team, adjudicator, feedback,
            Speaker.objects.create(team=team, name='Speaker'),
            Coach.objects.create(tournament_institution=registration, name='Coach'),
        ]
        for subject in subjects:
            meta = subject._meta
            with self.subTest(model=meta.model_name):
                url = reverse(f'admin:{meta.app_label}_{meta.model_name}_change', args=[subject.pk])
                content_type = ContentType.objects.get_for_model(subject)
                question_model = AdjudicatorFeedbackQuestion if subject == feedback else Question
                extra = {'from_adj': True, 'from_team': True} if subject == feedback else {}
                questions = [
                    question_model.objects.create(
                        tournament=tournament, for_content_type=content_type,
                        seq=index, text=f'{meta.model_name} question {index}', answer_type=Question.AnswerType.TEXT, **extra,
                    )
                    for index in range(8)
                ]
                Answer.objects.create(content_object=subject, question=questions[0], answer='First answer')
                self.assertContains(self.client.get(url), questions[-1].text)
                with CaptureQueriesContext(connection) as small:
                    response = self.client.get(url)
                self.assertContains(response, 'First answer')

                Answer.objects.bulk_create([
                    Answer(content_object=subject, question=question, answer=f'Answer {index}')
                    for index, question in enumerate(questions[1:], start=1)
                ])
                with self.assertNumQueries(len(small)):
                    response = self.client.get(url)
                self.assertContains(response, 'Answer 7')
