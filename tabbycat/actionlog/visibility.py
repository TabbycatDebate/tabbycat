from django.db.models import Exists, F, Func, JSONField, OuterRef, Q, Value

from users.permissions import get_permissions, Permission

from .models import ActionLogEntry

Action = ActionLogEntry.ActionType

# Use the resource's read permission, falling
# back to its management permission where there is no separate read grant.
ACTIONS = {
    Permission.VIEW_SETTINGS: (
        Action.OPTIONS_EDIT, Action.TOURNAMENT_CREATE, Action.TOURNAMENT_EDIT, Action.TOURNAMENT_DELETE,
        Action.ROUND_CREATE, Action.ROUND_EDIT, Action.ROUND_DELETE,
    ),
    Permission.VIEW_ADJ_BREAK: (Action.ADJUDICATOR_BREAK_SET,),
    Permission.EDIT_ADJ_TESTER: (Action.ADJUDICATOR_TESTER_SET,),
    Permission.VIEW_ADJUDICATORS: (
        Action.ADJUDICATOR_CREATE, Action.ADJUDICATOR_DELETE, Action.ADJUDICATOR_EDIT, Action.SIMPLE_IMPORT_ADJUDICATORS,
    ),
    Permission.VIEW_DEBATEADJUDICATORS: (Action.ADJUDICATORS_AUTO, Action.ADJUDICATORS_SAVE),
    Permission.VIEW_ROUNDAVAILABILITIES_ADJ: (Action.AVAIL_ADJUDICATORS_SAVE,),
    Permission.VIEW_ROUNDAVAILABILITIES_TEAM: (Action.AVAIL_TEAMS_SAVE,),
    Permission.VIEW_ROUNDAVAILABILITIES_VENUE: (Action.AVAIL_VENUES_SAVE,),
    Permission.VIEW_ROUNDAVAILABILITIES: (Action.AVAIL_SAVE,),
    Permission.VIEW_CHECKIN: (
        Action.BALLOT_CHECKIN, Action.CHECKIN_ADJ_GENERATE, Action.CHECKIN_SPEAK_GENERATE, Action.CHECKIN_VENUES_GENERATE,
    ),
    Permission.VIEW_BALLOTSUBMISSIONS: (
        Action.BALLOT_CONFIRM, Action.BALLOT_CREATE, Action.BALLOT_DISCARD, Action.BALLOT_EDIT, Action.BALLOT_SUBMIT,
    ),
    Permission.VIEW_BREAK_CATEGORIES: (Action.BREAK_CATEGORIES_EDIT, Action.BREAK_CATEGORY_DELETE),
    Permission.VIEW_BREAK_ELIGIBILITY: (Action.BREAK_ELIGIBILITY_EDIT,),
    Permission.VIEW_BREAK: (
        Action.BREAK_DELETE, Action.BREAK_EDIT_REMARKS, Action.BREAK_GENERATE_ALL,
        Action.BREAK_GENERATE_ONE, Action.BREAK_UPDATE_ALL, Action.BREAK_UPDATE_ONE,
    ),
    Permission.VIEW_ADJ_ADJ_CONFLICTS: (Action.CONFLICTS_ADJ_ADJ_EDIT,),
    Permission.VIEW_ADJ_TEAM_CONFLICTS: (Action.CONFLICTS_ADJ_TEAM_EDIT,),
    Permission.VIEW_ADJ_INST_CONFLICTS: (Action.CONFLICTS_ADJ_INST_EDIT,),
    Permission.VIEW_TEAM_INST_CONFLICTS: (Action.CONFLICTS_TEAM_INST_EDIT,),
    Permission.VIEW_DEBATE: (
        Action.DEBATE_CREATE, Action.DEBATE_DELETE, Action.DEBATE_EDIT, Action.MATCHUP_SAVE,
        Action.DRAW_CONFIRM, Action.DRAW_CREATE, Action.DRAW_REGENERATE, Action.DRAW_RELEASE, Action.DRAW_UNRELEASE,
        Action.ROUND_ADVANCE, Action.ROUND_COMPLETE, Action.ROUND_START_TIME_SET, Action.SIDES_SAVE,
    ),
    Permission.VIEW_ADMIN_DRAW: (Action.DEBATE_IMPORTANCE_AUTO, Action.DEBATE_IMPORTANCE_EDIT, Action.DIVISIONS_SAVE),
    Permission.EDIT_ALLOCATESIDES: (Action.SIDE_PREALLOCATIONS_SAVE,),
    Permission.EDIT_FEEDBACKQUESTION: (Action.FEEDBACK_QUESTION_CREATE, Action.FEEDBACK_QUESTION_DELETE, Action.FEEDBACK_QUESTION_EDIT),
    Permission.VIEW_FEEDBACK: (
        Action.FEEDBACK_CONFIRM, Action.FEEDBACK_UNCONFIRM, Action.FEEDBACK_IGNORE, Action.FEEDBACK_UNIGNORE,
        Action.FEEDBACK_SAVE, Action.FEEDBACK_SUBMIT, Action.TEST_SCORE_EDIT, Action.UPDATE_ADJUDICATOR_SCORES,
        Action.ADJUDICATOR_NOTE_SET,
    ),
    Permission.VIEW_INSTITUTIONS: (
        Action.INSTITUTION_CREATE, Action.INSTITUTION_DELETE, Action.INSTITUTION_EDIT, Action.SIMPLE_IMPORT_INSTITUTIONS,
    ),
    Permission.VIEW_MOTION: (Action.MOTION_DELETE, Action.MOTION_EDIT, Action.MOTIONS_RELEASE, Action.MOTIONS_UNRELEASE, Action.INFO_SLIDE_RELEASE),
    Permission.VIEW_PREFORMEDPANELS: (
        Action.PREFORMED_PANELS_ADJUDICATOR_AUTO, Action.PREFORMED_PANELS_ADJUDICATOR_EDIT, Action.PREFORMED_PANELS_CREATE,
        Action.PREFORMED_PANELS_DEBATES_AUTO, Action.PREFORMED_PANELS_DELETE, Action.PREFORMED_PANELS_IMPORTANCE_AUTO,
        Action.PREFORMED_PANELS_IMPORTANCE_EDIT,
    ),
    Permission.VIEW_SPEAKER_CATEGORIES: (Action.SPEAKER_CATEGORIES_EDIT, Action.SPEAKER_CATEGORY_DELETE),
    Permission.VIEW_SPEAKER_ELIGIBILITY: (Action.SPEAKER_ELIGIBILITY_EDIT,),
    Permission.VIEW_TEAMS: (
        Action.TEAM_CREATE, Action.TEAM_DELETE, Action.TEAM_EDIT, Action.SIMPLE_IMPORT_TEAMS,
        Action.SPEAKER_CREATE, Action.SPEAKER_DELETE, Action.SPEAKER_EDIT,
    ),
    Permission.VIEW_ROOMCATEGORIES: (Action.VENUE_CATEGORIES_EDIT, Action.VENUE_CATEGORY_CREATE, Action.VENUE_CATEGORY_DELETE),
    Permission.VIEW_ROOMCONSTRAINTS: (Action.VENUE_CONSTRAINTS_EDIT,),
    Permission.VIEW_ROOMS: (Action.VENUE_CREATE, Action.VENUE_DELETE, Action.VENUE_EDIT, Action.SIMPLE_IMPORT_VENUES),
    Permission.VIEW_ROOMALLOCATIONS: (Action.VENUES_AUTOALLOCATE, Action.VENUES_SAVE),
    Permission.EDIT_QUESTIONS: (Action.QUESTION_CREATE, Action.QUESTION_DELETE, Action.QUESTION_EDIT),
    Permission.VIEW_REGISTRATION: (
        Action.INSTITUTION_REGISTER, Action.TEAM_REGISTER, Action.ADJUDICATOR_REGISTER, Action.SPEAKER_REGISTER, Action.REGISTRATION_CONFIRM,
    ),
    Permission.VIEW_EVENTS: (Action.SCHEDULE_EVENT_CREATE, Action.SCHEDULE_EVENT_DELETE, Action.SCHEDULE_EVENT_EDIT),
}
# Instance-level invitations have no tournament grant.
SUPERUSER_ONLY = {Action.USER_INVITE}

CONFLICT_FIELDS = {
    Permission.VIEW_ADJ_ADJ_CONFLICTS: ('adjudicator', 'adjudicator_conflicts'),
    Permission.VIEW_ADJ_TEAM_CONFLICTS: ('adjudicator', 'team_conflicts'),
    Permission.VIEW_ADJ_INST_CONFLICTS: ('adjudicator', 'institution_conflicts'),
    Permission.VIEW_TEAM_INST_CONFLICTS: ('team', 'institution_conflicts'),
}

# An ordinary edit can also change a separately protected field. Formset
# producers include the union of changed field names at the top level.
PROTECTED_FIELDS = {
    Permission.VIEW_ROOMCONSTRAINTS: ('venue_constraints', 'remove_venue_constraints'),
    Permission.VIEW_ADJ_BREAK: ('breaking',),
    Permission.VIEW_FEEDBACK_OVERVIEW: ('base_score', 'trainee'),
    Permission.VIEW_PARTICIPANT_CONTACT: ('email', 'phone'),
    Permission.VIEW_PARTICIPANT_GENDER: ('gender', 'pronoun'),
    Permission.VIEW_PRIVATE_URLS: ('url_key',),
    Permission.VIEW_CHECKIN: ('barcode',),
    Permission.VIEW_CUSTOM_ANSWERS: ('answers',),
    Permission.VIEW_ADMIN_DRAW: ('bracket', 'room_rank', 'importance', 'result_status', 'flags'),
    Permission.VIEW_DEBATEADJUDICATORS: ('adjudicators',),
}

# Formset rows and inline objects can belong to another permission domain.
REFERENCES = {
    'adjallocation.adjudicatoradjudicatorconflict': Permission.VIEW_ADJ_ADJ_CONFLICTS,
    'adjallocation.adjudicatorteamconflict': Permission.VIEW_ADJ_TEAM_CONFLICTS,
    'adjallocation.adjudicatorinstitutionconflict': Permission.VIEW_ADJ_INST_CONFLICTS,
    'adjallocation.teaminstitutionconflict': Permission.VIEW_TEAM_INST_CONFLICTS,
    'adjfeedback.adjudicatorfeedbackquestion': Permission.EDIT_FEEDBACKQUESTION,
    'adjfeedback.adjudicatorfeedback': Permission.VIEW_FEEDBACK,
    'breakqual.breakcategory': Permission.VIEW_BREAK_CATEGORIES,
    'motions.motion': Permission.VIEW_MOTION,
    'motions.roundmotion': Permission.VIEW_MOTION,
    'participants.speakercategory': Permission.VIEW_SPEAKER_CATEGORIES,
    'participants.team': Permission.VIEW_TEAMS,
    'participants.speaker': Permission.VIEW_TEAMS,
    'participants.adjudicator': Permission.VIEW_ADJUDICATORS,
    'participants.institution': Permission.VIEW_INSTITUTIONS,
    'registration.question': Permission.EDIT_QUESTIONS,
    'results.ballotsubmission': Permission.VIEW_BALLOTSUBMISSIONS,
    'tournaments.scheduleevent': Permission.VIEW_EVENTS,
    'venues.venue': Permission.VIEW_ROOMS,
    'venues.venuecategory': Permission.VIEW_ROOMCATEGORIES,
    'venues.venueconstraint': Permission.VIEW_ROOMCONSTRAINTS,
}


def allowed_types(permissions):
    return {action for grant, actions in ACTIONS.items() if grant in permissions for action in actions}


def permitted_entries(entries, permissions):
    entries = entries.filter(type__in=allowed_types(permissions))
    # Check all nested labels in SQL so counts, pages and detail lookups agree.
    labels = [label for label, grant in REFERENCES.items() if grant in permissions]
    for key in ('items', 'related_objects'):
        refs = Func(F('change_data'), Value(f'$.{key}[*].content_type'), function='jsonb_path_query_array', output_field=JSONField())
        entries = entries.alias(refs=refs).filter(Q(change_data__isnull=True) | Q(refs__contained_by=labels))

    hidden_fields = [name for grant, names in PROTECTED_FIELDS.items() if grant not in permissions for name in names]
    if hidden_fields:
        entries = entries.filter(
            Q(change_data__isnull=True) | ~Q(change_data__has_key='changed_fields') |
            ~Q(change_data__changed_fields__has_any_keys=hidden_fields),
        )
    for permission, (parent, field) in CONFLICT_FIELDS.items():
        if permission in permissions:
            continue
        entries = entries.exclude(
            Q(content_type__model=permission.split('.')[1]) |
            (Q(content_type__model=parent) & (
                Q(change_data__contains={'changed_fields': [field]}) |
                Q(change_data__contains={'changed_fields': ['remove_' + field]})
            )),
        )
    return entries


def visible_actions(user, tournament=None):
    entries = ActionLogEntry.objects.all()
    if tournament is not None:
        entries = entries.filter(tournament=tournament)
    if user.is_superuser:
        return entries
    # The database editor (no tournament argument) exposes raw model fields,
    # so it must only ever receive entries with full access.
    allowed = entries.none()
    for scope in get_permissions(user):
        if tournament is None or scope.pk == tournament.pk:
            full = permitted_entries(entries.filter(tournament=scope), scope.permissions)
            if tournament is not None and Permission.VIEW_ACTIONLOGENTRIES in scope.permissions:
                return entries.filter(type__in=Action.values).annotate(
                    restricted=~Exists(full.filter(pk=OuterRef('pk'))),
                )
            allowed |= full
    return allowed


def filter_history(actions, params):
    """Use identical filters for the history page and its live notifications."""
    for key in ('type', 'agent'):
        if params.get(key):
            actions = actions.filter(**{key: params[key]})
    if params.get('user'):
        actions = actions.filter(user__username__icontains=params['user'])
    return actions
