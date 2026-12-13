from itertools import islice, zip_longest
from typing import List, Optional, TYPE_CHECKING

from django.utils.encoding import force_str
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from participants.utils import get_side_history
from standings.templatetags.standingsformat import metricformat, rankingformat
from tournaments.models import Round
from tournaments.utils import get_side_name
from utils.tables import TabbycatTableBuilder

from .generator.bphungarian import BPHungarianDrawGenerator

if TYPE_CHECKING:
    from participants.models import Team

    from .models import Debate


class BaseDrawTableBuilder(TabbycatTableBuilder):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.side_history_separator = " " if self.tournament.pref('teams_in_debate') == 4 else " / "

    def _prepend_side_header(self, side, name, abbr, text_only=False):
        # Translators: e.g. "Affirmative: Rank", "Government: Draw strength",
        # "Opening government: Total speaker score", "Closing opposition: Number of firsts"
        tooltip = _("%(side)s: %(metric)s") % {
            'side': get_side_name(self.tournament, side, 'full'),
            'metric': name.capitalize(),
        }
        tooltip = tooltip.capitalize()
        key = format_html("{}<br>{}", get_side_name(self.tournament, side, 'abbr'), abbr)

        # Never use icons in this type of column, because we need to differentiate between sides
        header = {
            'key': key,  # no need to translate
            'tooltip': tooltip,
            'text': abbr if text_only else key,
        }

        return header

    def _side_history_by_team(self, side_histories, teams):
        """Given a list of side histories (returned by get_side_history()),
        returns cells that can be used to show the side history for each team
        in `teams`."""
        # Note that the spaces used in the separator are nonbreaking spaces, not normal spaces
        return [{'text': self.side_history_separator.join(map(str, side_histories[team.id])) if team is not None else self.BLANK_TEXT}
                for team in teams]


class PublicDrawTableBuilder(BaseDrawTableBuilder):

    def get_sides(self, debates: List['Debate']) -> int:
        return max([dt.side for debate in debates for dt in debate.debateteams], default=self.tournament.pref('teams_in_debate') - 1) + 1

    def add_debate_team_columns(self, debates, highlight=[]):
        all_sides_confirmed = all(debate.sides_confirmed for debate in debates)  # should already be fetched

        for side in range(self.get_sides(debates)):
            # For BP team names are often longer than the full position label
            if self.tournament.pref('teams_in_debate') > 2:
                side_name = get_side_name(self.tournament, side, 'abbr')
            else:
                side_name = get_side_name(self.tournament, side, 'full').title()

            team_data = []
            for debate, hl in zip_longest(debates, highlight):
                if side >= len(debate.teams):
                    team_data.append({'text': self.BLANK_TEXT})
                    continue

                team = debate.get_team(side)
                if debate.is_bye and side == 0:
                    team_data.append(self._team_cell(team, subtext=_("Bye"), show_emoji=True, highlight=team == hl))
                    continue

                subtext = None if (all_sides_confirmed or not debate.sides_confirmed) else side_name
                team_data.append(self._team_cell(team, subtext=subtext, show_emoji=True, highlight=team == hl))

            title = side_name if all_sides_confirmed else _("Team %(num)d") % {'num': side + 1}
            header = {'key': side, 'title': title}
            self.add_column(header, team_data)


class AdminDrawTableBuilder(PublicDrawTableBuilder):
    """This just builds on the public draw table builder, so just extend it."""

    def add_room_rank_columns(self, debates):
        header = {
            'key': "room-rank",
            'icon': 'chart-no-axes-column',
            'tooltip': _("Room rank of this debate"),
        }
        self.add_column(header, [debate.room_rank for debate in debates])

    def add_debate_bracket_columns(self, debates):
        header = {
            'key': "bracket",
            'icon': 'chart-no-axes-column',
            'tooltip': _("Bracket of this debate"),
        }

        def _fmt(x):
            if int(x) == x:
                return int(x)
            return x

        self.add_column(header, [_fmt(debate.bracket) for debate in debates])

    def _debate_standings_headers(self, standings, info_method, sides, limit=None):
        info_list = getattr(standings, info_method)()
        headers = []
        for i, info in enumerate(islice(info_list, limit)):
            for side in range(sides):
                header = self._prepend_side_header(side, info['name'], info['abbr'])
                headers.append(header)
        return headers

    def _add_debate_standing_columns(self, debates, standings, itermethod, infomethod, formattext, formatsort, limit=None):
        standings_by_debate = [standings.get_standings(d.teams) if not d.is_bye else None for d in debates]
        sides = self.get_sides(debates)
        cells = []

        ncols = len(list(getattr(standings, infomethod)())) * sides
        for debate in standings_by_debate:
            if debate is None:
                row = [self.BLANK_TEXT] * ncols
            else:
                row = []
                iterators = [islice(getattr(standing, itermethod)(), limit) for standing in debate]
                for metrics in zip(*iterators):
                    for i, metric in enumerate(metrics):
                        cell = {'text': formattext(metric), 'sort': formatsort(metric)}
                        if i == 0:
                            cell['class'] = 'highlight-col'
                        row.append(cell)
                    for i in range(sides - len(metrics)):
                        row.append({'text': self.BLANK_TEXT})
            cells.append(row)

        headers = self._debate_standings_headers(standings, infomethod, sides, limit)
        self.add_columns(headers, cells)

    def add_debate_metric_columns(self, debates, standings):
        """Adds metric columns for the teams in the debate, ordered first by
        metric, then by side. For example, in a two-team format with metrics
        (wins, speaker score, who-beat-whom), the column order would be:
            A:Wins, N:Wins, A:Spk, N:Spk, A:WBW, N:WBW
        """
        def formatsort(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return 99999

        # In BP, only list first two metrics, there's not enough space for more
        limit = 2 if self.tournament.pref('teams_in_debate') > 2 else None

        return self._add_debate_standing_columns(debates, standings, 'itermetrics',
                'metrics_info', metricformat, formatsort, limit)

    def add_debate_seed_columns(self, debates):
        sides = self.get_sides(debates)
        headers = []
        cells = []

        for debate in debates:
            if debate is None:
                row = [self.BLANK_TEXT] * sides
            else:
                row = []
                for team in debate.teams:
                    row.append({'text': team.seed, 'sort': team.seed})
                for i in range(sides - len(debate.teams)):
                    row.append({'text': self.BLANK_TEXT})
            cells.append(row)

        for side in range(sides):
            header = self._prepend_side_header(side, 'Seed', 'seed')
            headers.append(header)

        self.add_columns(headers, cells)

    def add_debate_ranking_columns(self, debates, standings):
        def formatsort(x):
            return x[0] or 99999
        return self._add_debate_standing_columns(debates, standings, 'iterrankings',
                'rankings_info', rankingformat, formatsort)

    def add_debate_side_history_columns(self, debates, round):
        # Teams should be prefetched in debates, so don't use a new Team queryset to collate teams

        def get_team_or_none(debate: 'Debate', side: int) -> Optional['Team']:
            try:
                return debate.get_team(side)
            except IndexError:
                return None

        teams_by_side = [[get_team_or_none(d, side) if not d.is_bye else None for d in debates] for side in range(self.get_sides(debates))]
        all_teams = [team for d in debates for team in d.teams]
        side_histories = get_side_history(all_teams, self.tournament.sides, round.seq)

        for i, (side, teams) in enumerate(zip(self.tournament.sides, teams_by_side)):
            name = _("side history<br>\n(number of times the team has been on each side before this round)")
            # Translators: Abbreviation for "side history"
            abbr = _("SH")
            header = self._prepend_side_header(side, name, abbr)
            cells = self._side_history_by_team(side_histories, teams)
            if i == 0:
                for cell in cells:
                    cell['class'] = 'highlight-col'
            self.add_column(header, cells)


class BasePositionBalanceReportTableBuilder(BaseDrawTableBuilder):
    """Really more of a mixin than a builder, just adds some common
    functionality."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.exponent = self.tournament.pref('bp_position_cost_exponent')
        self.pullup_penalty = self.tournament.pref('draw_pullup_penalty')

        cost_pref = self.tournament.pref('bp_position_cost')
        α = self.tournament.pref('bp_renyi_order')  # noqa: N806
        if cost_pref == "entropy":
            self.position_cost_func = BPHungarianDrawGenerator.get_entropy_position_cost_function(α)
        else:
            self.position_cost_func = getattr(BPHungarianDrawGenerator, BPHungarianDrawGenerator.POSITION_COST_FUNCTIONS[cost_pref])

    def get_position_cost(self, pos, team):
        before = self.side_histories_before[team.id]
        return self.position_cost_func(pos, before) ** self.exponent

    def get_pullup_cost(self, team, bracket_level):
        info = self.standings.get_standing(team)
        team.points = next(info.itermetrics(), 0) or 0
        team.npullups = info.metrics.get('npullups', 0)
        return BPHungarianDrawGenerator.get_pullup_cost(team, bracket_level, self.pullup_penalty)

    def get_assignment_cost(self, pos, team, bracket_level):
        pullup_cost = 0 if bracket_level is None else self.get_pullup_cost(team, bracket_level)
        return self.get_position_cost(pos, team) + pullup_cost

    def swing_room_count(self, debates):
        if not debates or debates[0].round.draw_type != Round.DrawType.POWERPAIRED:
            return 0
        if not self.tournament.pref('bp_swing_teams_in_bottom_brackets'):
            return 0
        swing_count = sum(info.team.is_swing for info in self.standings)
        room_count = (swing_count + 3) // 4
        if not room_count:
            return 0
        # The preference may have been enabled after this draw was generated.
        swing_debates = [debate for debate in debates if any(dt.team.is_swing for dt in debate.debateteam_set.all())]
        return room_count if swing_debates == debates[-room_count:] else 0

    def add_npullups_column(self, teams):
        if not self.pullup_penalty:
            return

        npullups_infos = self.standings.get_standings(teams)
        header = {
            'key': 'npullups',
            'title': force_str(_("PU")),
            'tooltip': force_str(_("Number of pullups before this round")),
        }
        self.add_column(header, [metricformat(info.metrics.get('npullups', 0))
                for info in npullups_infos])

    def get_imbalance_category(self, team):
        """Returns the highlighting category for the team. Requires
        `self.side_histories_before` and `self.side_histories_now` to be
        populated.

        Categories work like this:
         - Teams that sunk from ideal to non-ideal: "danger"
         - Teams that could have gone from non-ideal to ideal, but didn't: "danger"
         - Teams that were so imbalanced last round that they are still non-ideal,
           but still did the best they could: "warning"
         - Teams that resolved a previous imbalance: "success"
         - Teams that were ideal both before and now: None

        "Ideal" means that their history is as even as possible, i.e., the
        maximum and minimum number in the history differ by at most 1.
        """
        before = self.side_histories_before[team.id]
        now = self.side_histories_now[team.id]

        ideal_before = max(before) - min(before) <= 1
        ideal_now = max(now) - min(now) <= 1

        if ideal_before and ideal_now:
            return None
        elif ideal_before and not ideal_now:
            return "danger", "regression", 1
        elif ideal_now and not ideal_before:
            return "success", "resolved", 4
        elif now.count(min(before)) < before.count(min(before)):
            return "warning", "improving", 3
        else:
            return "danger", "still-bad", 2


class PositionBalanceReportSummaryTableBuilder(BasePositionBalanceReportTableBuilder):

    STATUSES = {
        "regression": gettext_lazy("Went from balanced to imbalanced"),
        "resolved": gettext_lazy("Went from imbalanced to balanced"),
        "improving": gettext_lazy("Best improvement possible, still imbalanced"),
        "still-bad": gettext_lazy("Was imbalanced and still imbalanced"),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.sort_key = "cost"

    def build(self, draw, teams, side_histories_before, side_histories_now, standings):
        self.side_histories_before = side_histories_before
        self.side_histories_now = side_histories_now
        self.standings = standings

        # Filter for just those teams that are "noteworthy"
        teams = [team for team in teams if self.get_imbalance_category(team) is not None]
        self.add_team_columns(teams)

        # First metric
        if len(self.standings.metric_keys) == 0:  # special case: no metrics used
            header = {
                'key': "pts",
                'title': "?",
                'tooltip': _("No metrics in the team standings precedence"),
            }
            self.add_column(header, [0] * len(teams))
        else:
            metric_info = next(self.standings.metrics_info())
            header = {
                'key': "pts",  # always use 'pts' to make it more predictable
                'title': force_str(metric_info['abbr']),
                'tooltip': force_str(metric_info['name']),
            }
            cells = []
            infos = self.standings.get_standings(teams)
            for info in infos:
                points = info.metrics[metric_info['key']]
                cells.append({
                    'text': metricformat(points),
                    'sort': points,
                })
            self.add_column(header, cells)

        self.add_npullups_column(teams)

        # Sides
        sides_lookup = {dt.team_id: dt.side for debate in draw
                for dt in debate.debateteam_set.all()}
        swing_room_start = len(draw) - self.swing_room_count(draw)
        bracket_levels = {dt.team_id: debate.bracket if i < swing_room_start else None
                for i, debate in enumerate(draw)
                for dt in debate.debateteam_set.all()}
        sides = [sides_lookup[team.id] for team in teams]
        poses = [self.tournament.sides.index(side) for side in sides]  # used later
        names = {side: get_side_name(self.tournament, side, 'abbr') for side in self.tournament.sides}
        header = {'key': "side", 'title': _("Side"),
                  'tooltip': _("Position this round")}
        self.add_column(header, [names[side] for side in sides])

        # Side counts before and now
        header = {'key': "before", 'title': _("Before"),
                  'tooltip': _("Side history before this round")}
        cells = self._side_history_by_team(self.side_histories_before, teams)
        self.add_column(header, cells)

        header = {'key': "after", 'title': _("After"),
                  'tooltip': _("Side history after this round")}
        side_histories_now_highlighted = []
        for team, pos in zip(teams, poses):
            history = [str(x) for x in self.side_histories_now[team.id]]
            history[pos] = "<strong>" + history[pos] + "</strong>"
            history_str = self.side_history_separator.join(history)
            side_histories_now_highlighted.append(history_str)
        self.add_column(header, side_histories_now_highlighted)

        cost_tooltip = (_("Position cost + pullup penalty") if self.pullup_penalty else _("Position cost"))
        header = {'key': "cost", 'title': _("Cost"), 'tooltip': cost_tooltip}
        cells = [metricformat(self.get_assignment_cost(pos, team, bracket_levels[team.id]))
                for pos, team in zip(poses, teams)]
        self.add_column(header, cells)

        # Status
        cells = []
        for team in teams:
            style, category, sort = self.get_imbalance_category(team)
            cells.append({
                'text': self.STATUSES[category],
                'sort': sort,
                'class': 'text-' + style,
            })
        self.add_column({'key': 'status', 'title': _("Status")}, cells)

        # Sort by points as secondary sort (will be sorted by cost in Vue)
        self.data.sort(key=lambda x: x[1].get('sort', 0), reverse=True)


class PositionBalanceReportDrawTableBuilder(BasePositionBalanceReportTableBuilder):

    def build(self, debates, teams, side_histories_before, side_histories_now, standings):
        self.debates = debates
        self.teams = teams
        self.side_histories_before = side_histories_before
        self.side_histories_now = side_histories_now
        self.standings = standings
        self.swing_rooms = self.swing_room_count(debates)

        self.add_permitted_points_column()

        # Just act as if all sides are confirmed (i.e. ignore the sides_confirmed field)
        # If any sides aren't confirmed, there will be a warning on the page.
        for side in self.tournament.sides:
            self.add_all_columns_for_team(side)

        self.highlight_column = 0  # highlight first row of a new bracket

    def add_permitted_points_column(self):
        if len(self.standings.metric_keys) == 0:  # special case: no metrics used
            points = [0] * len(self.standings)
        else:
            first_metric = self.standings.metric_keys[0]
            points = [info.metrics[first_metric] or 0 for info in self.standings]
            points.sort(reverse=True)

        pref = self.tournament.pref('bp_pullup_distribution')
        define_rooms_func = getattr(BPHungarianDrawGenerator, BPHungarianDrawGenerator.DEFINE_ROOM_FUNCTIONS[pref])
        if self.swing_rooms:
            regular_points = [next(info.itermetrics(), 0) or 0 for info in self.standings if not info.team.is_swing]
            rooms, _swing_rooms = BPHungarianDrawGenerator.define_rooms_with_swings(
                regular_points, len(points) - len(regular_points), define_rooms_func)
        else:
            rooms = define_rooms_func(points)
        cells = []
        for index, (_, allowed) in enumerate(rooms):
            strs = [metricformat(x) for x in sorted(allowed, reverse=True)]
            if index >= len(rooms) - self.swing_rooms:
                strs.insert(0, _("Swing teams"))
            else:
                strs[0] = "<strong>%s</strong>" % strs[0]
            cells.append(", ".join(strs))
        header = {
            'key': "room",
            'icon': "chart-no-axes-column-increasing",
            'tooltip': _("Teams with this many points are permitted in this debate<br>\n(bracket in bold)"),
        }
        self.add_column(header, cells)

    def add_all_columns_for_team(self, side):
        teams = [debate.get_team(side) for debate in self.debates]
        side_abbr = get_side_name(self.tournament, side, 'abbr')

        self.add_team_columns(teams, key=side_abbr, show_emoji=False)

        # Highlight the team column
        for row in self.data:
            row[-1]['class'] = 'highlight-col'

        # Points of team
        if len(self.standings.metric_keys) == 0:  # special case: no metrics used
            header = {
                'key': "pts" + side_abbr,
                'tooltip': _("No metrics in the team standings precedence"),
                'icon': 'star',
            }
            self.add_column(header, [0] * len(teams))
        else:
            metric_info = next(self.standings.metrics_info())
            header = {
                'key': "pts" + side_abbr,  # always use 'pts' to make it more predictable
                'tooltip': _("%(team)s: %(metric)s") % {'team': side_abbr, 'metric': metric_info['name']},
                'icon': 'star',
            }
            infos = self.standings.get_standings(teams)
            self.add_column(header, [metricformat(info.metrics[metric_info['key']]) for info in infos])

        self.add_npullups_column(teams)

        # Side history after last round
        header = self._prepend_side_header(side, _("side history before this round"), _("Sides"), text_only=True)
        cells = self._side_history_by_team(self.side_histories_before, teams)
        self.add_column(header, cells)

        cost_tooltip = (_("position cost + pullup penalty")
                if self.pullup_penalty else _("position cost"))
        header = self._prepend_side_header(side, cost_tooltip, _("Cost"), text_only=True)
        pos = self.tournament.sides.index(side)
        swing_room_start = len(self.debates) - self.swing_rooms
        bracket_levels = [debate.bracket if i < swing_room_start else None for i, debate in enumerate(self.debates)]
        cells = [metricformat(self.get_assignment_cost(pos, team, bracket_levels[i]))
                for i, team in enumerate(teams)]
        self.add_column(header, cells)

        # Highlight according to category
        for row, team in zip(self.data, teams):
            category = self.get_imbalance_category(team)
            if category is None:
                continue
            for cell in row[-4:]:
                cell['class'] = cell.get('class', '') + ' table-' + category[0]
