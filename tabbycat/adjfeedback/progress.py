"""Utilities to compute which feedback has been submitted and not submitted
by participants of the tournament.

The calculations are based around individual "trackers", each one representing
one expected piece of feedback, or an unexpected piece of feedback if there is
one. Each tracker reports whether is expected, submitted and fulfilled. Then,
instances of aggregation classes (subclasses of BaseFeedbackProgress)
instantiate a collection of trackers for a particular source (team or
adjudicator).
 """

import logging
from collections import defaultdict
from operator import attrgetter

from django.db.models import F

from adjallocation.models import DebateAdjudicator
from adjfeedback.models import AdjudicatorFeedback
from draw.models import DebateTeam
from draw.types import DebateSide
from results.models import TeamScoreByAdj
from results.prefetch import populate_confirmed_ballots
from tournaments.models import Round

from .utils import expected_feedback_targets, feedback_stages, team_feedback_expected_targets

logger = logging.getLogger(__name__)


class BaseFeedbackExpectedSubmissionTracker:
    """Represents a single piece of expected feedback."""

    expected = True

    def __init__(self, source):
        self.source = source  # either a DebateTeam or a DebateAdjudicator

    @property
    def round(self):
        return self.source.debate.round

    @property
    def count(self):
        return len(self.acceptable_submissions())

    @property
    def fulfilled(self):
        return self.count == 1

    def acceptable_submissions(self):
        if not hasattr(self, '_acceptable_submissions'):
            self._acceptable_submissions = self.get_acceptable_submissions()
        return self._acceptable_submissions

    def get_acceptable_submissions(self):
        """Subclasses should override this method to provide an iterable of
        acceptable submissions. Users of this class might pre-populate
        the `_acceptable_submissions` attribute to avoid duplicate database
        hits."""
        raise NotImplementedError

    def submission(self):
        if self.fulfilled:
            return self.acceptable_submissions()[0]
        else:
            return None

    def acceptable_target_names(self):
        return [adj.get_public_name(self.round.tournament) for adj in self.acceptable_targets()]


class FeedbackExpectedSubmissionFromTeamTracker(BaseFeedbackExpectedSubmissionTracker):
    """Represents a single piece of expected feedback from a team on any valid
    adjudicator in a panel."""

    def __init__(self, source, enforce_orallist=True, allow_multiple=False):
        self.enforce_orallist = enforce_orallist
        self.allow_multiple = allow_multiple
        return super().__init__(source)

    @property
    def fulfilled(self):
        if self.allow_multiple:
            return self.count >= 1
        return super().fulfilled

    def acceptable_targets(self):
        """For a team, this must be the adjudicator who delivered the oral
        adjudication. If the chair was rolled, then it is one of the majority
        adjudicators; if the chair was in the majority, then it must be the
        chair.

        For consensus adjudications and where information about splitting
        adjudicators is not shown publicly, the above-described rule can't be
        enforced, so instead we just expect it to be on any adjudicator on the
        panel."""

        if self.enforce_orallist and hasattr(self.source.debate, '_feedback_orallists'):
            return self.source.debate._feedback_orallists

        ballot = self.source.debate.confirmed_ballot if self.enforce_orallist else None
        if ballot and ballot.result.is_voting:
            majority = ballot.result.majority_adjudicators()
            chair = self.source.debate.adjudicators.chair
            if chair in majority:
                return [chair]
            else:
                return majority

        else:
            return list(self.source.debate.adjudicators.voting())

    def get_acceptable_submissions(self):
        return self.source.adjudicatorfeedback_set.filter(confirmed=True,
                source_team=self.source,
                adjudicator__in=self.acceptable_targets()).select_related(
                'source_team', 'adjudicator', 'adjudicator__institution')


class FeedbackExpectedSubmissionFromTeamOnSingleAdjudicatorTracker(BaseFeedbackExpectedSubmissionTracker):
    """Represents a single piece of expected feedback from a team on a single
    adjudicator."""

    def __init__(self, source, target=None):
        self.target = target
        return super().__init__(source)

    def acceptable_targets(self):
        return [self.target]

    def get_acceptable_submissions(self):
        return self.source.adjudicatorfeedback_set.filter(confirmed=True,
                source_team=self.source, adjudicator=self.target).select_related(
                'source_team', 'adjudicator', 'adjudicator__institution')


class FeedbackExpectedSubmissionFromAdjudicatorTracker(BaseFeedbackExpectedSubmissionTracker):
    """Represents a single piece of expected feedback from an adjudicator."""

    def __init__(self, source, target):
        self.target = target
        return super().__init__(source)

    def acceptable_targets(self):
        return [self.target]

    def get_acceptable_submissions(self):
        return self.source.adjudicatorfeedback_set.filter(confirmed=True,
                source_adjudicator=self.source, adjudicator=self.target).select_related(
                'source_adjudicator', 'adjudicator', 'adjudicator__institution')


class FeedbackUnexpectedSubmissionTracker:
    """Represents a single piece of unexpected feedback."""

    expected = False
    fulfilled = False

    def __init__(self, feedback):
        self.feedback = feedback  # an AdjudicatorFeedback instance

    @property
    def round(self):
        return self.feedback.round

    @property
    def count(self):
        return 1

    def submission(self):
        return self.feedback


class BaseFeedbackProgress:
    """Class to compute feedback submitted or owed by a participant.

    Rather than just counting and comparing aggregates, everything is compared
    at the individual feedback level using objects called "trackers". This
    ensures that feedbacks that were actually submitted match those that were
    expected."""

    def __init__(self, tournament):
        self.show_unexpected = tournament.pref('show_unexpected_feedback')

    def get_expected_trackers(self):
        raise NotImplementedError

    def get_submitted_feedback(self):
        raise NotImplementedError

    def expected_trackers(self):
        if not hasattr(self, "_expected_trackers"):
            self._expected_trackers = self.get_expected_trackers()
        return self._expected_trackers

    def submitted_feedback(self):
        if not hasattr(self, "_submitted_feedback"):
            self._submitted_feedback = self.get_submitted_feedback()
        return self._submitted_feedback

    def expected_feedback(self):
        """Returns a list of AdjudicatorFeedback objects that are submitted
        as expected (including where more are submitted than expected)."""
        return [feedback for tracker in self.expected_trackers()
                for feedback in tracker.acceptable_submissions()]

    def unexpected_trackers(self):
        """Returns a list of trackers for feedback that was submitted but not
        expected to be there."""
        if self.show_unexpected:
            return [FeedbackUnexpectedSubmissionTracker(feedback) for feedback in
                self.submitted_feedback() if feedback not in self.expected_feedback()]
        else:
            return []

    def fulfilled_trackers(self):
        """Returns a list of trackers that are fulfilled."""
        return [tracker for tracker in self.expected_trackers() if tracker.fulfilled]

    def trackers(self):
        """Returns a list of all trackers, sorted by round."""
        return sorted(self.expected_trackers() + self.unexpected_trackers(),
                key=lambda x: x.round.seq)

    def num_submitted(self):
        """Returns the number of feedbacks that were submitted, including
        duplicate and unexpected submissions."""
        return len(self.submitted_feedback())

    def num_expected(self):
        """Returns the number of feedbacks that are expected from this participant."""
        return len(self.expected_trackers())

    def num_fulfilled(self):
        """Returns the number of feedbacks that are correctly submitted,
        excluding those where more than one feedback was submitted but only
        one was expected."""
        return len(self.fulfilled_trackers())

    def num_unsubmitted(self):
        return self.num_expected() - self.num_fulfilled()

    def coverage(self):
        """Returns the number of fulfilled feedbacks divided by the number
        of expected feedbacks."""
        if self.num_expected() == 0:
            return 1.0
        return self.num_fulfilled() / self.num_expected()

    def _prefetch_tracker_acceptable_submissions(self, trackers, tracker_identifier, feedback_identifier):
        trackers_by_identifier = {}
        for tracker in trackers:
            tracker._acceptable_submissions = []
            identifier = tracker_identifier(tracker)
            trackers_by_identifier[identifier] = tracker
        for feedback in self.submitted_feedback():
            identifier = feedback_identifier(feedback)
            try:
                tracker = trackers_by_identifier[identifier]
            except KeyError:
                continue
            if feedback.adjudicator in tracker.acceptable_targets():
                tracker._acceptable_submissions.append(feedback)


def _populate_feedback_orallists(debates):
    # The saved team result already includes the chair's casting vote, if needed.
    # Read each adjudicator's vote on that same ballot's winning team.
    saved_votes = TeamScoreByAdj.objects.filter(
        ballot_submission__debate_id__in={debate.pk for debate in debates},
        ballot_submission__confirmed=True, ballot_submission__single_adj=False,
        debate_team__teamscore__ballot_submission_id=F('ballot_submission_id'),
        debate_team__teamscore__win=True, win__isnull=False,
    ).values_list('ballot_submission__debate_id', 'debate_adjudicator__adjudicator_id', 'win')
    votes_by_debate = defaultdict(list)
    for debate_id, adj_id, win in saved_votes:
        votes_by_debate[debate_id].append((adj_id, win))

    missing = []
    for debate in debates:
        panel = debate.adjudicators
        voting = {adj.pk: adj for adj in panel.voting()}
        votes = votes_by_debate[debate.pk]
        if len(votes) == len(voting) and voting.keys() == {adj_id for adj_id, _ in votes}:
            majority = [voting[adj_id] for adj_id, win in votes if win]
            if majority:
                debate._feedback_orallists = [panel.chair] if panel.chair in majority else majority
                continue
        missing.append(debate)

    # Older ballots may lack the saved per-adjudicator results.
    if missing:
        populate_confirmed_ballots(missing, results=True)


class FeedbackProgressForTeam(BaseFeedbackProgress):
    """Class to compute feedback submitted or owed by a team."""

    def __init__(self, team, tournament=None):
        self.team = team
        if tournament is None:
            tournament = team.tournament
        self.orallist_stages = self._orallist_stages(tournament)
        feedback_policy = tournament.pref("feedback_from_teams")
        expected_targets = team_feedback_expected_targets(feedback_policy)
        self.allow_multiple = feedback_policy in ['all-voting-adjs-allowed', 'all-adjs-allowed']
        self.expect_orallists = expected_targets == 'orallist'
        self.expect_all_voting_adjs = expected_targets == 'all-voting-adjs'
        self.expect_all_adjs = expected_targets == 'all-adjs'
        self.stages = feedback_stages(tournament, 'feedback_from_teams_rounds')
        super().__init__(tournament)

    @staticmethod
    def _orallist_stages(tournament):
        if (team_feedback_expected_targets(tournament.pref("feedback_from_teams")) != "orallist" or
                not tournament.pref("show_splitting_adjudicators")):
            return set()
        return {stage for stage, preference in (
            (Round.Stage.PRELIMINARY, "ballots_per_debate_prelim"),
            (Round.Stage.ELIMINATION, "ballots_per_debate_elim"),
        ) if tournament.pref(preference) == "per-adj"}

    @staticmethod
    def _submitted_feedback_queryset_operations(queryset, stages):
        # this is also used by get_feedback_progress
        return queryset.filter(confirmed=True,
            source_team__debate__round__stage__in=stages).select_related(
            'adjudicator', 'adjudicator__institution', 'source_team__debate__round')

    def get_submitted_feedback(self):
        queryset = AdjudicatorFeedback.objects.filter(source_team__team=self.team)
        return self._submitted_feedback_queryset_operations(queryset, self.stages)

    @staticmethod
    def _debateteam_queryset_operations(queryset, stages, orallist_stages):
        # this is also used by get_feedback_progress
        debateteams = queryset.exclude(side=DebateSide.BYE).filter(
            debate__ballotsubmission__confirmed=True,
            debate__ballotsubmission__forfeit=False,
            debate__round__silent=False,
            debate__round__stage__in=stages,
        ).select_related('debate', 'debate__round').prefetch_related(
            'debate__debateadjudicator_set__adjudicator')
        if debates := [dt.debate for dt in debateteams if dt.debate.round.stage in orallist_stages]:
            _populate_feedback_orallists(debates)
        return debateteams

    def _get_debateteams(self):
        if not hasattr(self, '_debateteams'):
            self._debateteams = self._debateteam_queryset_operations(
                self.team.debateteam_set, self.stages, self.orallist_stages)
        return self._debateteams

    def get_expected_trackers(self):
        debateteams = self._get_debateteams()
        if self.expect_all_voting_adjs or self.expect_all_adjs:
            # If teams submit on every relevant adjudicator, there is one tracker for each
            # adjudicator in each debate for which there is a confirmed ballot
            # and the round is not silent.
            trackers = [FeedbackExpectedSubmissionFromTeamOnSingleAdjudicatorTracker(dt, adj)
                        for dt in debateteams
                        for adj in (dt.debate.adjudicators.all() if self.expect_all_adjs
                                    else dt.debate.adjudicators.voting())]
            self._prefetch_tracker_acceptable_submissions(trackers,
                    attrgetter('source', 'target'),
                    attrgetter('source_team', 'adjudicator'))

        elif self.expect_orallists:
            # If teams submit only on orallists, there is one tracker for each
            # debate for which there is a confirmed ballot, and the round is not
            # silent.
            trackers = [FeedbackExpectedSubmissionFromTeamTracker(
                            dt, dt.debate.round.stage in self.orallist_stages, self.allow_multiple)
                        for dt in debateteams]
            self._prefetch_tracker_acceptable_submissions(trackers,
                        attrgetter('source'), attrgetter('source_team'))
        else:
            trackers = []

        return trackers


class FeedbackProgressForAdjudicator(BaseFeedbackProgress):
    """Class to compute feedback submitted or owed by an adjudicator."""

    def __init__(self, adjudicator, tournament=None):
        self.adjudicator = adjudicator
        if tournament is None:
            tournament = adjudicator.tournament
        if tournament is None:
            logger.warning("No tournament specified and adjudicator %s has no tournament", adjudicator)
            self.stages = [Round.Stage.PRELIMINARY]
        else:
            self.feedback_paths = tournament.pref('feedback_paths')
            self.stages = feedback_stages(tournament, 'feedback_paths_rounds')
        super().__init__(tournament)

    @staticmethod
    def _submitted_feedback_queryset_operations(queryset, stages):
        # this is also used by get_feedback_progress
        return queryset.filter(confirmed=True,
            source_adjudicator__debate__round__stage__in=stages).select_related(
            'adjudicator', 'adjudicator__institution', 'source_adjudicator__debate__round')

    def get_submitted_feedback(self):
        queryset = AdjudicatorFeedback.objects.filter(source_adjudicator__adjudicator=self.adjudicator)
        return self._submitted_feedback_queryset_operations(queryset, self.stages)

    @staticmethod
    def _debateadjudicator_queryset_operations(queryset, stages):
        # this is also used by get_feedback_progress
        return queryset.filter(
            debate__ballotsubmission__confirmed=True,
            debate__round__stage__in=stages,
        ).select_related('debate', 'debate__round').prefetch_related(
            'debate__debateadjudicator_set__adjudicator')

    def _get_debateadjudicators(self):
        if not hasattr(self, '_debateadjudicators'):
            self._debateadjudicators = self._debateadjudicator_queryset_operations(
                self.adjudicator.debateadjudicator_set, self.stages)
        return self._debateadjudicators

    def get_expected_trackers(self):
        """Trackers are as follows:
          - Chairs owe on everyone in their panel.
          - Panellists owe on chairs if the relevant tournament preference is enabled.
        """
        debateadjs = self._get_debateadjudicators()

        trackers = []
        for debateadj in debateadjs:
            for target, _ in expected_feedback_targets(debateadj, self.feedback_paths):
                trackers.append(FeedbackExpectedSubmissionFromAdjudicatorTracker(debateadj, target))

        self._prefetch_tracker_acceptable_submissions(trackers,
                attrgetter('source', 'target'), attrgetter('source_adjudicator', 'adjudicator'))

        return trackers


def get_feedback_progress(tournament):
    """Returns a list of FeedbackProgressForTeam objects and a list of
    FeedbackProgressForAdjudicator objects.

    This function pre-populates the FeedbackProgress objects to avoid needing
    duplicate SQL queries for every team and adjudicator, so it should be used
    for performance when the feedback progress of all teams and adjudicators is
    needed."""

    teams_progress = []
    adjs_progress = []

    teams = tournament.team_set.select_related('institution').prefetch_related('speaker_set')

    submitted_feedback_by_team_id = {team.id: [] for team in teams}
    submitted_feedback_teams = AdjudicatorFeedback.objects.filter(
            source_team__team__in=teams).select_related('source_team')
    team_stages = feedback_stages(tournament, 'feedback_from_teams_rounds')
    submitted_feedback_teams = FeedbackProgressForTeam._submitted_feedback_queryset_operations(
        submitted_feedback_teams, team_stages)
    for feedback in submitted_feedback_teams:
        submitted_feedback_by_team_id[feedback.source_team.team_id].append(feedback)

    debateteams_by_team_id = {team.id: [] for team in teams}
    debateteams = DebateTeam.objects.filter(team__in=teams)
    debateteams = FeedbackProgressForTeam._debateteam_queryset_operations(
        debateteams, team_stages, FeedbackProgressForTeam._orallist_stages(tournament))
    for debateteam in debateteams:
        debateteams_by_team_id[debateteam.team_id].append(debateteam)

    for team in teams:
        progress = FeedbackProgressForTeam(team, tournament)
        progress._submitted_feedback = submitted_feedback_by_team_id[team.id]
        progress._debateteams = debateteams_by_team_id[team.id]
        teams_progress.append(progress)

    adjudicators = tournament.adjudicator_set.select_related('institution')

    submitted_feedback_by_adj_id = {adj.id: [] for adj in adjudicators}
    submitted_feedback_adjs = AdjudicatorFeedback.objects.filter(
            source_adjudicator__adjudicator__in=adjudicators).select_related('source_adjudicator')
    adj_stages = feedback_stages(tournament, 'feedback_paths_rounds')
    submitted_feedback_adjs = FeedbackProgressForAdjudicator._submitted_feedback_queryset_operations(
        submitted_feedback_adjs, adj_stages)
    for feedback in submitted_feedback_adjs:
        submitted_feedback_by_adj_id[feedback.source_adjudicator.adjudicator_id].append(feedback)

    debateadjs_by_adj_id = {adj.id: [] for adj in adjudicators}
    debateadjs = DebateAdjudicator.objects.filter(adjudicator__in=adjudicators)
    debateadjs = FeedbackProgressForAdjudicator._debateadjudicator_queryset_operations(debateadjs, adj_stages)
    for debateadj in debateadjs:
        debateadjs_by_adj_id[debateadj.adjudicator_id].append(debateadj)

    for adj in adjudicators:
        progress = FeedbackProgressForAdjudicator(adj, tournament)
        progress._submitted_feedback = submitted_feedback_by_adj_id[adj.id]
        progress._debateadjudicators = debateadjs_by_adj_id[adj.id]
        adjs_progress.append(progress)

    return teams_progress, adjs_progress
