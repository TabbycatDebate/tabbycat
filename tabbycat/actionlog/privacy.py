"""Display policy shared by the tournament feed, API and action log admin.

The WebSocket group has no individual viewer, so snapshots never assume
permission to decode names. Never parse names back out of composite strings.
"""

from collections import defaultdict

from django.apps import apps
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from options.utils import use_team_code_names

from .schema import normalize_change_data

PEOPLE = {'participants.speaker', 'participants.adjudicator', 'participants.coach'}
FEEDBACK = {'adjfeedback.adjudicatorfeedback', 'adjfeedback.adjudicatorbasescorehistory'}
TEAM_OBJECTS = {
    'participants.team', 'draw.debate', 'draw.debateteam', 'draw.teamsideallocation',
    'registration.invitation', 'motions.debateteammotionpreference',
    'results.ballotsubmission', 'breakqual.breakingteam', 'adjallocation.adjudicatorteamconflict',
    'adjallocation.teaminstitutionconflict', 'adjallocation.debateadjudicator', 'venues.venueconstraint',
}
PERSON_RELATIONS = {
    'adjallocation.adjudicatorteamconflict': ('adjudicator',),
    'adjallocation.adjudicatoradjudicatorconflict': ('adjudicator1', 'adjudicator2'),
    'adjallocation.adjudicatorinstitutionconflict': ('adjudicator',),
    'adjallocation.debateadjudicator': ('adjudicator',),
    'adjallocation.preformedpaneladjudicator': ('adjudicator',),
    'venues.venueconstraint': ('subject',),
    **{label: ('adjudicator',) for label in FEEDBACK},
}
PERSON_OBJECTS = PEOPLE | PERSON_RELATIONS.keys()


def anonymous_subject(obj):
    if obj is None:
        return False
    label = obj._meta.label_lower
    if label in PEOPLE:
        return obj.anonymous
    return any(getattr(getattr(obj, attr), 'anonymous', False) for attr in PERSON_RELATIONS.get(label, ()))


def protected(label, tournament):
    if label in TEAM_OBJECTS and (not tournament or use_team_code_names(tournament, True)):
        return True
    return label in PERSON_OBJECTS and (not tournament or tournament.pref('participant_code_names') != 'off')


def display_snapshot(entry):
    """Prefer the historical name unless current visibility rules require masking it."""
    if not entry.content_type_id:
        return entry.object_repr
    label = f'{entry.content_type.app_label}.{entry.content_type.model}'
    if label in PERSON_OBJECTS and anonymous_subject(entry.content_object):
        return _('Redacted')
    if not protected(label, entry.tournament):
        return entry.object_repr
    obj = entry.content_object
    if obj is not None:
        if label in ('draw.debate', 'results.ballotsubmission'):
            return entry.get_content_object_display()
        if label in FEEDBACK:
            obj = obj.adjudicator
        if label in PEOPLE | FEEDBACK | {'participants.team'}:
            return obj.code_name or _('Redacted')
    return _('Redacted')


def hidden_references(rows, tournament):
    """Check current anonymity in batches, including names embedded in conflicts."""
    grouped = defaultdict(set)
    for row in rows:
        grouped[row['content_type']].add(row['object_id'])

    hidden = set()
    for label, ids in grouped.items():
        if protected(label, tournament):
            hidden.update((label, pk) for pk in ids)
        elif label in PERSON_OBJECTS:
            queryset = apps.get_model(label)._base_manager.all()
            relations = PERSON_RELATIONS.get(label, ())
            if relations:
                queryset = queryset.prefetch_related(*relations)
            objects = queryset.in_bulk(ids)
            hidden.update((label, pk) for pk in ids if pk not in objects or anonymous_subject(objects[pk]))
    return hidden


def display_changes(entry):
    """Return a safe copy. Unrecognized legacy payloads must not pass through raw."""
    try:
        data = normalize_change_data(entry.change_data)
    except ValidationError:
        return None
    if not data:
        return None
    keys = ('items', 'related_objects')
    hidden = hidden_references((row for key in keys for row in data.get(key, [])), entry.tournament)
    for key in keys:
        if key in data:
            data[key] = [
                {**row, 'object_repr': _('Redacted')} if (row['content_type'], row['object_id']) in hidden else row
                for row in data[key]
            ]
    return data
