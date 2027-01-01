import datetime
import logging
import random
import string

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q
from django.utils import timezone
from django.utils.html import conditional_escape, escape
from django.utils.translation import gettext as _

from tournaments.models import ScheduleEvent

from .models import DebateIdentifier, Event, PersonIdentifier, VenueIdentifier

logger = logging.getLogger(__name__)


def generate_identifier(length=6):
    """Generates a random identifier and saves it to the database."""
    chars = string.ascii_uppercase + string.digits
    return ''.join(random.SystemRandom().choice(chars) for _ in range(length))


IDENTIFIER_CLASSES = {
    'participants.Person': PersonIdentifier,
    'draw.Debate': DebateIdentifier,
    'venues.Venue': VenueIdentifier,
}


def delete_identifiers(queryset):
    klass = IDENTIFIER_CLASSES[queryset.model._meta.label]
    attr = klass.instance_attr
    return klass.objects.filter(**{attr + '__in': queryset}).delete()


def get_unexpired_checkins(tournament, window_preference_type):
    filters = Q(tournament=tournament)
    if window_preference_type:
        start = datetime.timedelta(hours=tournament.pref(window_preference_type))
        time_window = timezone.now() - start
        filters &= Q(time__gte=time_window)

    return Event.objects.filter(filters).select_related('identifier').order_by('time')


def get_self_checkin_windows(tournament):
    """Returns the periods during which participants can check themselves in
    when self-checkins are restricted to the schedule, as a chronological list
    of (start, end) tuples. Overlapping periods are merged, and an end of None
    means the period never closes.

    Self-checkins are open during check-in events: from an event's start time
    until its end time or, if it has no end time, until the next event in the
    schedule starts."""
    events = list(tournament.scheduleevent_set.order_by('start_time'))
    starts = [event.start_time for event in events]

    windows = []
    for event in events:
        if event.type != ScheduleEvent.Types.CHECK_IN:
            continue

        start, end = event.start_time, event.end_time
        if end is None:
            end = next((later_start for later_start in starts if later_start > start), None)
        elif end <= start:
            continue

        if windows and (windows[-1][1] is None or start <= windows[-1][1]):
            # Overlaps (or touches) the previous period, so extend that instead
            last_start, last_end = windows[-1]
            windows[-1] = (last_start, None if last_end is None or end is None else max(last_end, end))
        else:
            windows.append((start, end))

    return windows


def get_self_checkin_status(tournament):
    """Returns a tuple `(is_open, window)`, where `is_open` is whether
    participants can currently check themselves in through their private URLs.
    If self-checkins are restricted to the schedule, `window` is the (start,
    end) tuple of the self-checkin period that is currently open or, if none
    is, of the next one to open. Otherwise, or if there are no current or
    future periods, `window` is None."""
    if not tournament.pref('public_checkins_submit'):
        return False, None
    if not tournament.pref('public_checkins_submit_scheduled'):
        return True, None

    now = timezone.now()
    for start, end in get_self_checkin_windows(tournament):
        if end is None or end > now:
            return start <= now, (start, end)
    return False, None


def self_checkins_open(tournament):
    """Returns whether participants can currently check themselves in through
    their private URLs."""
    return get_self_checkin_status(tournament)[0]


def create_identifiers(model_to_make, items_to_check):
    kind = model_to_make.instance_attr
    identifiers_to_make = items_to_check.filter(checkin_identifier__isnull=True)

    for item in identifiers_to_make:
        model_to_make.objects.create(**{kind: item})

    return


def single_checkin(instance, events):
    instance.checked_icon = ''
    instance.checked_in = False
    try:
        identifier = instance.checkin_identifier
        instance.barcode = identifier.barcode
        instance.checked_tooltip = _("Not checked in (barcode %(barcode)s)") % {'barcode': escape(identifier.barcode)}
    except ObjectDoesNotExist:
        identifier = None
        instance.barcode = None
        instance.checked_tooltip = _("Not checked in; no barcode assigned")

    if identifier:
        instance.time = next((e['time'] for e in events if e['identifier__barcode'] == identifier.barcode), None)
        if instance.time:
            instance.checked_in = True
            instance.checked_icon = 'check'
            instance.checked_tooltip = _("checked in at %(time)s") % {'time': instance.time.strftime('%H:%M')}
    return instance


def multi_checkin(team, events, t):
    team.checked_icon = ''
    team.checked_in = False
    tooltips = []

    for speaker in team.speaker_set.all():
        speaker = single_checkin(speaker, events)
        name = conditional_escape(speaker.get_public_name(t))
        if speaker.checked_in:
            tooltip = _("%(speaker)s checked in at %(time)s.") % {'speaker': name, 'time': speaker.time.strftime('%H:%M')}
        else:
            tooltip = _("%(speaker)s is missing.") % {'speaker': name}
        tooltips.append(tooltip)

    team.checked_tooltip = " ".join(tooltips)

    check_ins = sum(s.checked_in for s in team.speaker_set.all())
    nsubstantives = t.pref('substantive_speakers')
    if check_ins >= nsubstantives:
        team.checked_in = True
        team.checked_icon = 'check'
    elif check_ins == nsubstantives - 1:
        team.checked_in = True
        team.checked_icon = 'shuffle'

    return team


def get_checkins(queryset, t, window_preference_type):
    events = get_unexpired_checkins(t, window_preference_type).values(
        'time', 'identifier__barcode')
    for instance in queryset:
        if hasattr(instance, 'use_institution_prefix'):
            instance = multi_checkin(instance, events, t)
        else:
            instance = single_checkin(instance, events)

    return queryset
