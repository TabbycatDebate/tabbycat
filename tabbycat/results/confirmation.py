from django.core.exceptions import ValidationError
from django.db.models import Window
from django.db.models.functions import Rank
from django.utils import timezone

from adjallocation.models import DebateAdjudicator
from draw.models import Debate
from motions.models import DebateTeamMotionPreference
from motions.utils import merge_motion_vetos, merge_motions

from .models import BallotSubmission
from .prefetch import populate_results
from .result import DebateResult


def lock_debate_for_confirmation(debate):
    debate.result_status = Debate.objects.select_for_update(no_key=True).values_list(
        'result_status', flat=True,
    ).get(pk=debate.pk)


def merge_and_confirm_individual_ballots(ballot, tournament):
    """Call after saving the individual ballot and its scores, with the debate locked."""
    debate = ballot.debate
    expected = set(debate.debateadjudicator_set.exclude(
        type=DebateAdjudicator.TYPE_TRAINEE,
    ).values_list('adjudicator_id', flat=True))
    if ballot.participant_submitter_id not in expected:
        return None

    ballots = list(debate.ballotsubmission_set.filter(
        participant_submitter_id__in=expected, discarded=False, single_adj=True,
    ).select_related('debate', 'participant_submitter').annotate(
        latest=Window(Rank(), partition_by='participant_submitter', order_by='-version'),
    ).filter(latest=1))
    if len(ballots) != len(expected):
        return None

    # A concurrent submission may have merged this set while we waited for the debate lock.
    if debate.ballotsubmission_set.filter(
        submitter_type=BallotSubmission.Submitter.AUTOMATION,
        version__gt=max(source.version for source in ballots),
    ).exists():
        return None

    populate_results(ballots, tournament)
    merged = BallotSubmission(
        debate=debate,
        submitter_type=BallotSubmission.Submitter.AUTOMATION,
        ip_address=ballot.ip_address,
        self_split=any(source.self_split for source in ballots),
    )
    result = DebateResult(merged, tournament=tournament)
    if result.populate_from_merge(*(source.result for source in ballots)) or not result.is_valid():
        return None

    motions = debate.ballotsubmission_set.filter(
        pk__in=[source.pk for source in ballots], motion__isnull=False,
    )
    try:
        merge_motions(merged, motions)
        vetos = merge_motion_vetos(merged, motions)
    except ValidationError:
        if debate.result_status != Debate.STATUS_CONFIRMED:
            debate.result_status = Debate.STATUS_POSTPONED
            debate.save(update_fields=['result_status'])
        return None

    merged.confirmed = True
    merged.confirm_timestamp = timezone.now()
    merged.save()
    result.save()
    DebateTeamMotionPreference.objects.bulk_create(vetos.values())
    debate.result_status = Debate.STATUS_CONFIRMED
    debate.save(update_fields=['result_status'])
    return merged
