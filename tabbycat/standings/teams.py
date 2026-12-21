"""Standings generator for teams."""

import logging
from builtins import round as builtins_round
from itertools import groupby
from statistics import mean

from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import (Avg, Count, Exists, F, FilteredRelation, FloatField, OuterRef, PositiveIntegerField,
    Prefetch, Q, StdDev, Subquery, Sum, Value)
from django.db.models.functions import Cast, NullIf, Round as RoundScore
from django.db.models.lookups import Exact, In
from django.utils.translation import gettext_lazy as _

from draw.models import Debate, DebateTeam
from draw.types import DebateSide
from results.models import BallotSubmission, TeamScore
from tournaments.models import Round

from .base import BaseStandingsGenerator
from .metrics import BaseMetricAnnotator, metricgetter, QuerySetMetricAnnotator, RepeatedMetricAnnotator, SCORE_PRECISION
from .ranking import BasicRankAnnotator, RankFromInstitutionAnnotator, SubrankAnnotator

logger = logging.getLogger(__name__)


# ==============================================================================
# Metric annotators
# ==============================================================================

class ElimProgressMetricAnnotator(BaseMetricAnnotator):
    """Metric for progress through the highest-priority general break."""

    key = "elim_progress"
    name = _("progression through elimination rounds")
    abbr = _("Elim")
    none_is_lowest = True

    def annotate(self, queryset, standings, round=None, tournament=None):
        tournament = tournament or getattr(round, 'tournament', None)
        if tournament is None:
            tournament = getattr(queryset.select_related('tournament').first(), 'tournament', None)
        if tournament is None:
            return
        category = tournament.breakcategory_set.filter(is_general=True).order_by('-priority', 'seq').first()

        category_rounds = Round.objects.filter(
            break_category=category,
            stage=Round.Stage.ELIMINATION,
        )
        if round is not None:
            category_rounds = category_rounds.filter(seq__lte=round.seq)
        round_levels = {
            round_id: level
            for level, round_id in enumerate(category_rounds.order_by('seq').values_list('id', flat=True))
        }

        debate_team_model = queryset.model.debateteam_set.rel.related_model
        debate_teams = debate_team_model.objects.filter(
            team_id__in=queryset.values_list('id', flat=True),
            debate__round_id__in=round_levels,
        ).prefetch_related(
            Prefetch(
                'teamscore_set',
                queryset=TeamScore.objects.filter(ballot_submission__confirmed=True),
                to_attr='confirmed_scores',
            ),
        ).order_by('team_id', '-debate__round__seq')

        progress_by_team_id = {}
        for team_id, rounds in groupby(debate_teams, key=lambda dt: dt.team_id):
            last_round = next(iter(rounds))
            won = bool(last_round.confirmed_scores and last_round.confirmed_scores[0].win)
            progress = (round_levels[last_round.debate.round_id] * 2 + won) / 2
            progress_by_team_id[team_id] = progress

        for info in standings.infoview():
            info.add_metric(self.key, progress_by_team_id.get(info.instance_id))


class TeamScoreQuerySetMetricAnnotator(QuerySetMetricAnnotator):
    """Base class for annotators that metrics based on conditional aggregations
    of TeamScore instances."""

    query_group = 'debateteam__teamscore'
    score_relation = 'debateteam__teamscore'
    scores_filtered = False
    function = None  # must be set by subclasses
    field = None  # must be set by subclasses
    output_field = None
    round_value = False

    where_value = None

    exclude_unconfirmed = True

    def get_field(self):
        """Subclasses with complicated fields override this method."""
        return self.score_relation + '__' + self.field

    def get_where_field(self):
        return self.get_field()

    def get_annotation_filter(self, round=None):
        if self.scores_filtered:
            return Q(**{self.get_where_field(): self.where_value}) if self.where_value is not None else Q()
        annotation_filter = Q(
            debateteam__debate__round__stage=Round.Stage.PRELIMINARY,
        )
        if round is not None:
            annotation_filter &= Q(debateteam__debate__round__seq__lte=round.seq)
        if self.exclude_unconfirmed:
            annotation_filter &= Q(debateteam__teamscore__ballot_submission__confirmed=True)
        if self.where_value is not None:
            annotation_filter &= Q(**{self.get_where_field(): self.where_value})
        return annotation_filter

    def get_annotation(self, round=None):
        annotation = self.function(self.get_field(), filter=self.get_annotation_filter(round), output_field=self.output_field)
        if self.round_value:
            return RoundScore(annotation, precision=SCORE_PRECISION)
        return annotation


class PointsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total number of points."""
    key = "points"
    name = _("points")
    abbr = _("Pts")

    function = Sum
    field = "points"
    output_field = PositiveIntegerField()

    def get_field(self):
        return F(super().get_field()) * F('debateteam__debate__round__weight')


class WinsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total number of wins."""
    key = "wins"
    name = _("wins")
    abbr = _("Wins")

    function = Count
    field = "win"
    where_value = True


class TotalSpeakerScoreMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total speaker score."""
    key = "speaks_sum"
    name = _("total speaker score")
    abbr = _("Spk")

    function = Sum
    field = "score"
    round_value = True


class AverageSpeakerScoreMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total speaker score."""
    key = "speaks_avg"
    name = _("average total speaker score")
    abbr = _("ATSS")

    function = Avg
    field = "score"
    round_value = True


class SpeakerScoreStandardDeviationMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total speaker score."""
    key = "speaks_stddev"
    name = _("speaker score standard deviation")
    abbr = _("SSD")
    ascending = True

    function = StdDev
    field = "score"
    round_value = True


class SumMarginMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for sum of margins."""
    key = "margin_sum"
    name = _("sum of margins")
    abbr = _("Marg")

    function = Sum
    field = "margin"
    round_value = True


class AverageMarginMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for average margin."""
    key = "margin_avg"
    name = _("average margin")
    abbr = _("AWM")

    function = Avg
    field = "margin"
    round_value = True


class AverageIndividualScoreMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total substantive speaker score."""
    key = "speaks_ind_avg"
    name = _("average individual speaker score")
    abbr = _("AISS")

    function = Avg
    query_group = 'debateteam__speakerscore'
    score_relation = 'debateteam__speakerscore'
    round_value = True

    def get_field(self):
        return self.score_relation + '__score'

    def get_annotation_filter(self, round=None):
        if self.scores_filtered:
            return Q()
        annotation_filter = Q(
            debateteam__debate__round__stage=Round.Stage.PRELIMINARY,
            debateteam__speakerscore__ballot_submission__confirmed=True,
            debateteam__speakerscore__ghost=False,
        )
        if round is not None:
            annotation_filter &= Q(debateteam__debate__round__seq__lte=round.seq)

        # `self.tournament` is only None if `queryset.first()` was None (see
        # `get_annotated_queryset()` below), in which case the filter doesn't
        # matter because the queryset is empty anyway.
        if self.tournament is not None:
            annotation_filter &= Q(debateteam__speakerscore__position__lte=self.tournament.last_substantive_position)

        return annotation_filter

    def get_annotated_queryset(self, queryset, round=None):
        if round is not None:
            self.tournament = round.tournament
        else:
            first_team = queryset.first()
            self.tournament = first_team.tournament if first_team is not None else None

        return super().get_annotated_queryset(queryset, round)


class BaseDrawStrengthMetricAnnotator(BaseMetricAnnotator):

    opponent_annotator = None
    round_value = False

    def annotate(self, queryset, standings, round=None, tournament=None):
        if not queryset.exists():
            return

        logger.info("Running opponents query for draw strength:")

        # Make a copy of teams queryset and annotate with opponents
        opponents_filter = ~Q(debateteam__debate__debateteam__team_id=F('id'))
        opponents_filter &= Q(debateteam__debate__round__stage=Round.Stage.PRELIMINARY)
        if round is not None:
            opponents_filter &= Q(debateteam__debate__round__seq__lte=round.seq)
        opponents_annotation = ArrayAgg('debateteam__debate__debateteam__team_id',
                filter=opponents_filter)
        logger.info("Opponents annotation: %s", str(opponents_annotation))
        teams_with_opponents = queryset.model.objects.annotate(opponent_ids=opponents_annotation)
        opponents_by_team = {team.id: team.opponent_ids or [] for team in teams_with_opponents}

        opponent_annotator = self.opponent_annotator()
        # Round the final draw strength, not the individual opponents' totals.
        opponent_annotator.round_value = False
        opp_metric_queryset = opponent_annotator.get_annotated_queryset(
                queryset[0].tournament.team_set.all(), round)
        opp_metric_queryset_teams = {team.id: team for team in opp_metric_queryset}

        for team in queryset:
            draw_strength = 0
            for opponent_id in opponents_by_team[team.id]:
                if opponent_id not in opp_metric_queryset_teams:
                    continue
                opp_metric = getattr(opp_metric_queryset_teams[opponent_id], self.opponent_annotator.key)
                if opp_metric is not None: # opp_metric is None when no debates have happened
                    draw_strength += opp_metric
            if self.round_value:
                draw_strength = builtins_round(draw_strength, SCORE_PRECISION)
            standings.add_metric(team, self.key, draw_strength)


class DrawStrengthByRankMetricAnnotator(BaseMetricAnnotator):
    key = "draw_strength_rank"
    name = _("draw strength by rank")
    abbr = _("DSR")

    ascending = True
    extra_only = True  # Cannot rank based on ranking

    def annotate(self, queryset, standings, round=None, tournament=None):
        if not queryset.exists():
            return

        logger.info("Running opponents query for rank draw strength:")

        team_filter = Q()
        # Make a copy of teams queryset and annotate with opponents
        opponents_filter = ~Q(debateteam__debate__debateteam__team_id=F('id'))
        opponents_filter &= Q(debateteam__debate__round__stage=Round.Stage.PRELIMINARY)
        if round is not None:
            opponents_filter &= Q(debateteam__debate__round__seq__lte=round.seq)
            team_filter &= Q(tournament=round.tournament)

        opponents_annotation = ArrayAgg('debateteam__debate__debateteam__team_id',
                filter=opponents_filter)
        logger.info("Opponents annotation: %s", str(opponents_annotation))
        teams_with_opponents = queryset.model.objects.filter(team_filter).annotate(opponent_ids=opponents_annotation)
        opponents_by_team = {team.id: team.opponent_ids or [] for team in teams_with_opponents}
        teams_by_id = {team.id: team for team in teams_with_opponents}

        for team in queryset:
            ranks = []
            for opponent_id in opponents_by_team[team.id]:
                if opponent_id not in teams_by_id:
                    continue
                if opponent := standings.infos.get(teams_by_id[opponent_id]):
                    ranks.append(opponent.rankings['rank'][0])
            ranks_without_none = [rank for rank in ranks if rank is not None]
            standings.add_metric(team, self.key, mean(ranks_without_none) if ranks_without_none else None)


class DrawStrengthByWinsMetricAnnotator(BaseDrawStrengthMetricAnnotator):
    """Metric annotator for draw strength."""
    key = "draw_strength"  # keep this key for backwards compatibility
    name = _("draw strength by wins")
    abbr = _("DS")
    opponent_annotator = PointsMetricAnnotator


class DrawStrengthBySpeakerScoreMetricAnnotator(BaseDrawStrengthMetricAnnotator):
    """Metric annotator for draw strength by score."""
    key = "draw_strength_speaks"
    name = _("draw strength by total speaker score")
    abbr = _("DSS")
    opponent_annotator = TotalSpeakerScoreMetricAnnotator
    round_value = True


class TeamPullupsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for number of times pulled up.

    How many teams the team has been pulled up (i.e., has a pullup flag in
    an associated DebateTeam object)."""

    key = "npullups"
    name = _("number of pullups")
    abbr = _("PU")

    query_group = 'debateteam'
    function = Count
    where_value = ['pullup']
    exclude_unconfirmed = False

    def get_field(self):
        return 'debateteam'

    def get_where_field(self):
        return 'debateteam__flags__contains'


class PullupDebatesMetricAnnotator(TeamPullupsMetricAnnotator):
    """Count each debate with a pull-up once for every team in the room."""

    key = "pullup_debates"
    name = _("number of times in pullup debates")
    abbr = _("SPu")

    where_value = None

    def get_annotation_filter(self, round=None):
        # Generators flag the pulled-up team. Avoid joining other teams into
        # the standings query, which would multiply counts for multi-team rooms.
        pullups = DebateTeam.objects.filter(debate_id=OuterRef('debateteam__debate_id'), flags__contains=['pullup'])
        return super().get_annotation_filter(round) & (
            Q(debateteam__debate__flags__contains=['pullup']) | Exists(pullups)
        )


class NumberOfAdjudicatorsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for number of votes given by a panel.

    The metric normalizes each debate to an assumed typical panel size. For
    example, if `self.adjs_per_debate == 3`, but a particular debate has a panel
    of five, then for that debate, a team winning on a 4-1 split will earn
    "2.4 votes" for that debate."""

    key = "num_adjs"
    name = _("number of adjudicators who voted for this team")
    abbr = _("Ballots")
    choice_name = _("votes/ballots carried")
    function = Sum

    def __init__(self, adjs_per_debate=3):
        self.adjs_per_debate = adjs_per_debate

    def get_field(self):
        return (Cast(self.score_relation + '__votes_given', FloatField()) /
            NullIf(self.score_relation + '__votes_possible', 0, output_field=FloatField()) *
            self.adjs_per_debate)

    def annotate_with_queryset(self, queryset, standings):
        # If the number of ballots carried by every team is an integer, then
        # it's probably (though not certainly) the case that there are no
        # "weird" cases causing any fractional numbers of votes due to
        # normalization. In that case, convert all metrics to integers.
        cast = int if all(t.num_adjs == int(t.num_adjs) for t in queryset if t.num_adjs is not None) else float
        for item in queryset:
            metric = item.num_adjs or 0
            standings.add_metric(item, self.key, cast(metric))


class NumberOfFirstsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    key = "firsts"
    name = _("number of firsts")
    abbr = _("1sts")

    function = Count
    field = "points"
    where_value = 3


class NumberOfSecondsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    key = "seconds"
    name = _("number of seconds")
    abbr = _("2nds")

    function = Count
    field = "points"
    where_value = 2


class NumberOfThirdsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    key = "thirds"
    name = _("number of thirds")
    abbr = _("3rds")

    function = Count
    field = "points"
    where_value = 1


class IronsMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for total number of times the team had a duplicate speech."""
    key = "num_iron"
    name = _("number of times ironed")
    abbr = _("Irons")
    ascending = True

    function = Count
    field = "has_ghost"
    where_value = True


class NumberOfDebatesMetricAnnotator(TeamScoreQuerySetMetricAnnotator):
    """Metric annotator for the number of debates the team has had a confirmed
    result in. Byes are not counted, as the team did not debate in them."""
    key = "num_debates"
    name = _("number of debates")
    abbr = _("Debates")

    function = Count

    def get_field(self):
        return self.score_relation

    def get_annotation_filter(self, round=None):
        return super().get_annotation_filter(round) & ~Q(debateteam__side=DebateSide.BYE)


class WhoBeatWhomMetricAnnotator(RepeatedMetricAnnotator):
    """Metric annotator for who-beat-whom. Use once for every who-beat-whom in
    the precedence."""

    key_prefix = "wbw"
    name_prefix = _("Who-beat-whom")
    abbr_prefix = _("WBW")
    choice_name = _("who-beat-whom")

    def get_team_scores(self, key, equal_teams, tsi, round):
        equal_teams.remove(tsi)
        other = equal_teams[0]
        ts = TeamScore.objects.filter(
            ballot_submission__confirmed=True,
            debate_team__team=tsi.team,
            debate_team__debate__debateteam__team=other.team,
            debate_team__debate__round__stage=Round.Stage.PRELIMINARY,
        )

        if round is not None:
            ts = ts.filter(debate_team__debate__round__seq__lte=round.seq)

        ts = ts.aggregate(Sum('points'))
        logger.info("who beat whom, %s %s vs %s %s: %s",
            tsi.team.short_name, key(tsi), other.team.short_name, key(other),
            ts["points__sum"])
        return ts

    def annotate(self, queryset, standings, round=None, tournament=None):
        key = metricgetter(self.keys)

        def who_beat_whom(tsi):
            equal_teams = [x for x in standings.infoview() if key(x) == key(tsi)]
            if len(equal_teams) != 2:
                return "n/a"  # fail fast if attempt to compare with an int

            ts = self.get_team_scores(key, equal_teams, tsi, round)
            return ts["points__sum"] or 0

        for tsi in standings.infoview():
            wbw = who_beat_whom(tsi)
            tsi.add_metric(self.key, wbw)


# ==============================================================================
# Standings generator
# ==============================================================================

class TeamStandingsGenerator(BaseStandingsGenerator):
    """Class for generating standings. An instance is configured with metrics
    and rankings in the constructor, and an iterable of Team objects is passed
    to its `generate()` method to generate standings. Example:

        generator = TeamStandingsGenerator(('points', 'speaker_score'), ('rank',))
        standings = generator.generate(teams)

    The generate() method returns a TeamStandings object.
    """

    TIEBREAK_FUNCTIONS = BaseStandingsGenerator.TIEBREAK_FUNCTIONS.copy()
    TIEBREAK_FUNCTIONS["shortname"] = lambda x: x.sort(key=lambda y: y.team.short_name)
    TIEBREAK_FUNCTIONS["institution"] = lambda x: x.sort(key=lambda y: y.team.institution.name)

    QUERYSET_TIEBREAK_FIELDS = BaseStandingsGenerator.QUERYSET_TIEBREAK_FIELDS.copy()
    QUERYSET_TIEBREAK_FIELDS["shortname"] = 'short_name'
    QUERYSET_TIEBREAK_FIELDS["institution"] = 'institution__name'

    metric_annotator_classes = {
        "elim_progress"       : ElimProgressMetricAnnotator,
        "points"              : PointsMetricAnnotator,
        "wins"                : WinsMetricAnnotator,
        "speaks_sum"          : TotalSpeakerScoreMetricAnnotator,
        "speaks_avg"          : AverageSpeakerScoreMetricAnnotator,
        "speaks_ind_avg"      : AverageIndividualScoreMetricAnnotator,
        "speaks_stddev"       : SpeakerScoreStandardDeviationMetricAnnotator,
        "draw_strength"       : DrawStrengthByWinsMetricAnnotator,
        "draw_strength_speaks": DrawStrengthBySpeakerScoreMetricAnnotator,
        "draw_strength_rank"  : DrawStrengthByRankMetricAnnotator,
        "margin_sum"          : SumMarginMetricAnnotator,
        "margin_avg"          : AverageMarginMetricAnnotator,
        "npullups"            : TeamPullupsMetricAnnotator,
        "pullup_debates"      : PullupDebatesMetricAnnotator,
        "num_adjs"            : NumberOfAdjudicatorsMetricAnnotator,
        "firsts"              : NumberOfFirstsMetricAnnotator,
        "seconds"             : NumberOfSecondsMetricAnnotator,
        "thirds"              : NumberOfThirdsMetricAnnotator,
        "num_iron"            : IronsMetricAnnotator,
        "num_debates"         : NumberOfDebatesMetricAnnotator,
        "wbw"                 : WhoBeatWhomMetricAnnotator,
    }

    ranking_annotator_classes = {
        "rank"            : BasicRankAnnotator,
        "subrank"         : SubrankAnnotator,
        "institution_rank": RankFromInstitutionAnnotator,
    }

    tournament_field = 'tournament'

    def get_queryset_for_metric_group(self, queryset, annotators, standings, tournament, round):
        group = annotators[0].query_group
        if group == 'debateteam__teamscore':
            alias = 'standings_team_scores'
        elif group == 'debateteam__speakerscore':
            if tournament is None:
                first = next(iter(standings.infoview()), None)
                tournament = first.instance.tournament if first is not None else None
            alias = 'standings_individual_scores'
        else:
            # Pull-up counts include debates with no confirmed result.
            return queryset

        tournament_ids = {info.instance.tournament_id for info in standings.infoview()}
        debates = Debate.objects.filter(round__stage=Round.Stage.PRELIMINARY, round__tournament_id__in=tournament_ids)
        if round is not None:
            debates = debates.filter(round__seq__lte=round.seq)
        ballots = BallotSubmission.objects.filter(
            confirmed=True, debate__round__tournament_id__in=tournament_ids,
        ).order_by().values('pk')
        condition = Q(debateteam__debate_id__in=Subquery(debates.order_by().values('pk')))
        # Keep "= TRUE" in SQL so PostgreSQL can hash this subplan once instead
        # of pulling IN into a repeated nested-loop join. Value(True) prevents
        # Django from simplifying away the comparison.
        condition &= Q(Exact(In(F(group + '__ballot_submission_id'), Subquery(ballots)), Value(True)))
        if group == 'debateteam__speakerscore':
            condition &= Q(**{group + '__ghost': False})
            if tournament is not None:
                condition &= Q(**{group + '__position__lte': tournament.last_substantive_position})

        for annotator in annotators:
            annotator.score_relation = alias
            annotator.scores_filtered = True
        return queryset.annotate(**{alias: FilteredRelation(
            group, condition=condition,
        )})
