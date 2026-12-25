from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView
from rest_framework.routers import SimpleRouter

from . import views

app_name = 'api'

pref_router = SimpleRouter(trailing_slash=False)
pref_router.register('preferences', views.TournamentPreferenceViewSet)

list_methods = {'get': 'list', 'post': 'create'}
detail_methods = {'get': 'retrieve', 'post': 'update', 'patch': 'partial_update', 'delete': 'destroy'}

urlpatterns = [

    path('',
        views.APIRootView.as_view(),
        name='root'),

    path('/schema', include([
        path('.yml', SpectacularAPIView.as_view(), name='schema'),
        path('/redoc/', SpectacularRedocView.as_view(url_name='api:schema'), name='redoc'),
    ])),

    path('/v1', include([
        path('',
            views.APIV1RootView.as_view(),
            name='v1-root'),

        path('/tournaments', include([

            path('',
                views.TournamentViewSet.as_view(list_methods),
                name='tournament-list'),

            path('/<slug:tournament_slug>', include([

                path('',
                    views.TournamentViewSet.as_view(detail_methods),
                    name='tournament-detail'),

                path('/motions', include([
                    path('',
                        views.MotionViewSet.as_view(list_methods),
                        name='motion-list'),
                    path('/<int:pk>',
                        views.MotionViewSet.as_view(detail_methods),
                        name='motion-detail'),
                ])),

                path('/feedback-questions', include([
                    path('',
                        views.FeedbackQuestionViewSet.as_view(list_methods),
                        name='feedbackquestion-list'),
                    path('/<int:pk>',
                        views.FeedbackQuestionViewSet.as_view(detail_methods),
                        name='feedbackquestion-detail'),
                ])),

                path('/feedback', include([
                    path('',
                        views.FeedbackViewSet.as_view(list_methods),
                        name='feedback-list'),
                    path('/<int:pk>',
                        views.FeedbackViewSet.as_view(detail_methods),
                        name='feedback-detail'),
                ])),

                path('/score-criteria', include([
                    path('',
                        views.ScoreCriterionViewSet.as_view(list_methods),
                        name='score-criteria-list'),
                    path('/<int:pk>',
                        views.ScoreCriterionViewSet.as_view(detail_methods),
                        name='score-criteria-detail'),
                ])),

                path('/questions', include([
                    path('',
                        views.QuestionViewSet.as_view(list_methods),
                        name='question-list'),
                    path('/<int:pk>',
                        views.QuestionViewSet.as_view(detail_methods),
                        name='question-detail'),
                ])),

                path('/rounds', include([
                    path('',
                        views.RoundViewSet.as_view(list_methods),
                        name='round-list'),

                    path('/<int:round_seq>', include([
                        path('',
                            views.RoundViewSet.as_view(detail_methods),
                            name='round-detail'),

                        path('/availabilities',
                            views.AvailabilitiesViewSet.as_view(),
                            name='availability-list'),

                        path('/side-allocations',
                            views.SideAllocationsView.as_view(),
                            name='sideallocation-list'),

                        path('/pairings', include([
                            path('',
                                views.PairingViewSet.as_view({'get': 'list', 'post': 'create', 'delete': 'delete_all'}),
                                name='pairing-list'),
                            path('/generate-draw',
                                views.GeneratePairingView.as_view(),
                                name='generate-pairing'),
                            path('/<int:debate_pk>', include([
                                path('',
                                    views.PairingViewSet.as_view(detail_methods),
                                    name='pairing-detail'),

                                path('/ballots', include([
                                    path('',
                                        views.BallotViewSet.as_view(list_methods),
                                        name='ballot-list'),
                                    path('/<int:pk>',
                                        views.BallotViewSet.as_view(detail_methods),
                                        name='ballot-detail'),
                                ])),
                                path('/checkin',
                                    views.DebateCheckinsView.as_view(),
                                    name='debate-checkin'),
                            ])),
                        ])),

                        path('/preformed-panels', include([
                            path('',
                                views.PreformedPanelViewSet.as_view({'get': 'list', 'post': 'create', 'delete': 'delete_all', 'put': 'add_blank'}),
                                name='preformedpanel-list'),
                            path('/<int:debate_pk>',
                                views.PreformedPanelViewSet.as_view(detail_methods),
                                name='preformedpanel-detail'),
                        ])),
                    ])),
                ])),

                path('/break-categories', include([

                    path('',
                        views.BreakCategoryViewSet.as_view(list_methods),
                        name='breakcategory-list'),

                    path('/<int:pk>', include([
                        path('',
                            views.BreakCategoryViewSet.as_view(detail_methods),
                            name='breakcategory-detail'),
                        path('/eligibility',
                            views.BreakEligibilityView.as_view(),
                            name='breakcategory-eligibility'),
                        path('/break',
                            views.BreakingTeamsView.as_view(
                                {'get': 'list', 'post': 'create', 'delete': 'destroy', 'patch': 'update'},
                            ),
                            name='breakcategory-break'),
                    ])),
                ])),

                path('/speaker-categories', include([

                    path('',
                        views.SpeakerCategoryViewSet.as_view(list_methods),
                        name='speakercategory-list'),

                    path('/<int:pk>', include([
                        path('',
                            views.SpeakerCategoryViewSet.as_view(detail_methods),
                            name='speakercategory-detail'),
                        path('/eligibility',
                            views.SpeakerEligibilityView.as_view(),
                            name='speakercategory-eligibility'),
                    ])),
                ])),

                path('/institutions',
                    views.InstitutionViewSet.as_view({'get': 'list'}),
                    name='institution-list'),
                path('/teams', include([
                    path('',
                         views.TeamViewSet.as_view(list_methods),
                         name='team-list'),
                    path('/<int:pk>',
                         views.TeamViewSet.as_view(detail_methods),
                         name='team-detail'),
                    path('/standings', include([
                        path('',
                            views.TeamStandingsView.as_view(),
                             name='team-standings'),
                        path('/rounds',
                            views.TeamRoundStandingsRoundsView.as_view({'get': 'list'}),
                            name='team-round-standings'),
                        path('/current-rounds',
                            views.TeamCurrentStandingsView.as_view({'get': 'list'}),
                            name='team-current-standings'),
                    ])),
                ])),
                path('/adjudicators', include([
                    path('',
                        views.AdjudicatorViewSet.as_view(list_methods),
                        name='adjudicator-list'),
                    path('/standings',
                        views.AdjudicatorStandingsView.as_view(),
                        name='adjudicator-standings'),
                    path('/<int:pk>', include([
                        path('',
                            views.AdjudicatorViewSet.as_view(detail_methods),
                            name='adjudicator-detail'),
                        path('/checkin',
                            views.AdjudicatorCheckinsView.as_view(),
                            name='adjudicator-checkin'),
                    ])),
                ])),
                path('/speakers', include([
                    path('',
                         views.SpeakerViewSet.as_view(list_methods),
                         name='speaker-list'),
                    path('/<int:pk>', include([
                        path('',
                            views.SpeakerViewSet.as_view(detail_methods),
                            name='speaker-detail'),
                        path('/checkin',
                            views.SpeakerCheckinsView.as_view(),
                            name='speaker-checkin'),
                    ])),
                    path('/standings', include([
                        path('',
                            views.SubstantiveSpeakerStandingsView.as_view(),
                            name='substantive-speaker-standings'),
                        path('/replies',
                            views.ReplySpeakerStandingsView.as_view(),
                            name='reply-speaker-standings'),
                        path('/rounds',
                            views.SpeakerRoundStandingsRoundsView.as_view({'get': 'list'}),
                            name='speaker-round-standings'),
                    ])),
                ])),
                path('/venues', include([
                    path('',
                        views.VenueViewSet.as_view(list_methods),
                        name='venue-list'),
                    path('/<int:pk>', include([
                        path('',
                            views.VenueViewSet.as_view(detail_methods),
                            name='venue-detail'),
                        path('/checkin',
                            views.VenueCheckinsView.as_view(),
                            name='venue-checkin'),
                    ])),
                ])),
                path('/venue-categories', include([
                    path('',
                        views.VenueCategoryViewSet.as_view(list_methods),
                        name='venuecategory-list'),
                    path('/<int:pk>',
                        views.VenueCategoryViewSet.as_view(detail_methods),
                        name='venuecategory-detail'),
                ])),

                path('/schedule-events', include([
                    path('',
                        views.ScheduleEventViewSet.as_view(list_methods),
                        name='scheduleevent-list'),
                    path('/<int:pk>',
                        views.ScheduleEventViewSet.as_view(detail_methods),
                        name='scheduleevent-detail'),
                ])),

                path('/action-log', include([
                    path('',
                        views.ActionLogEntryViewSet.as_view({'get': 'list'}),
                        name='actionlogentry-list'),
                    path('/<int:pk>',
                        views.ActionLogEntryViewSet.as_view({'get': 'retrieve'}),
                        name='actionlogentry-detail'),
                ])),

                path('/user-groups', include([
                    path('',
                        views.GroupViewSet.as_view(list_methods),
                        name='group-list'),
                    path('/<int:pk>',
                        views.GroupViewSet.as_view(detail_methods),
                        name='group-detail'),
                ])),

                path('/me',
                    views.ParticipantIdentificationView.as_view({'get': 'retrieve'}),
                    name='participant-me'),

                path('/webpush/register',
                    views.ParticipantWebPushDeviceViewSet.as_view({'post': 'create'}),
                    name='webpush-register'),

                path('/', include(pref_router.urls)),  # Preferences
            ])),
        ])),
        path('/institutions', include([
            path('',
                 views.GlobalInstitutionViewSet.as_view(list_methods),
                 name='global-institution-list'),
            path('/<int:pk>',
                 views.GlobalInstitutionViewSet.as_view(detail_methods),
                 name='global-institution-detail'),
        ])),

        path('/users', include([
            path('',
                views.UserViewSet.as_view(list_methods),
                name='user-list'),
            path('/me',
                views.OwnUserViewSet.as_view({'get': 'retrieve'}),
                name='user-me'),
            path('/<int:pk>',
                views.UserViewSet.as_view(detail_methods),
                name='user-detail'),
        ])),
    ])),
]
