"""Standings calculation. Pure Python, no Django imports.

Teams are ranked by the league's ordered rule list (default: win %, then
total points scored). Ties are broken *within the tied group only*:

* Each rule splits the tied group into sub-groups. As soon as a rule splits
  the group, every sub-group starts again from the first rule. That matters
  for head-to-head: after a three-way tie becomes a two-way tie, the two
  teams are compared on their games against each other only.
* Head-to-head only applies when every team in the tied group has played
  every other team in it; otherwise it would reward whoever happened to
  play the weaker opponent, so the rule is skipped.
* Teams still level after every rule share a rank (shown as "T-3").
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Hashable, Iterable, Sequence

TeamId = Hashable


@dataclass(frozen=True)
class GameRecord:
    team_a: TeamId
    team_b: TeamId
    score_a: int
    score_b: int

    @property
    def winner(self) -> TeamId:
        return self.team_a if self.score_a > self.score_b else self.team_b


@dataclass
class StandingRow:
    team_id: TeamId
    wins: int = 0
    losses: int = 0
    points_for: int = 0
    points_against: int = 0
    rank: int = 0
    tied: bool = False
    decided_by: str | None = None
    opponents: dict = field(default_factory=lambda: defaultdict(lambda: [0, 0]), repr=False)

    @property
    def played(self) -> int:
        return self.wins + self.losses

    @property
    def win_pct(self) -> float:
        return self.wins / self.played if self.played else 0.0

    @property
    def point_diff(self) -> int:
        return self.points_for - self.points_against


def _metric(rule: str, row: StandingRow, group: set[TeamId]):
    if rule == "win_pct":
        return row.win_pct
    if rule == "points_for":
        return row.points_for
    if rule == "point_diff":
        return row.point_diff
    if rule == "head_to_head":
        wins = sum(row.opponents[o][0] for o in group if o != row.team_id)
        losses = sum(row.opponents[o][1] for o in group if o != row.team_id)
        return wins / (wins + losses) if wins + losses else 0.0
    raise ValueError(f"Unknown ranking rule {rule!r}")


def _all_played(group: list[TeamId], rows: dict[TeamId, StandingRow]) -> bool:
    return all(sum(rows[a].opponents[b]) > 0 for a, b in combinations(group, 2))


def _order(group: list[TeamId], rows, rules: Sequence[str]) -> list[list[TeamId]]:
    """Split `group` into ordered tie-groups."""
    if len(group) <= 1:
        return [group]
    members = set(group)
    for rule in rules:
        if rule == "head_to_head" and not _all_played(group, rows):
            continue
        buckets: dict = defaultdict(list)
        for team in group:
            buckets[_metric(rule, rows[team], members)].append(team)
        if len(buckets) > 1:
            ordered: list[list[TeamId]] = []
            for value in sorted(buckets, reverse=True):
                for team in buckets[value]:
                    rows[team].decided_by = rule
                ordered.extend(_order(buckets[value], rows, rules))
            return ordered
    return [group]


def compute_standings(
    team_ids: Iterable[TeamId],
    games: Iterable[GameRecord],
    rules: Sequence[str],
    names: dict[TeamId, str] | None = None,
) -> list[StandingRow]:
    """Ranked rows for every team, including teams that haven't played yet."""
    rows = {t: StandingRow(t) for t in team_ids}
    for game in games:
        if game.team_a not in rows or game.team_b not in rows:
            continue
        winner = game.winner
        loser = game.team_b if winner == game.team_a else game.team_a
        rows[winner].wins += 1
        rows[loser].losses += 1
        rows[winner].opponents[loser][0] += 1
        rows[loser].opponents[winner][1] += 1
        rows[game.team_a].points_for += game.score_a
        rows[game.team_a].points_against += game.score_b
        rows[game.team_b].points_for += game.score_b
        rows[game.team_b].points_against += game.score_a

    names = names or {}
    groups = _order(sorted(rows, key=lambda t: str(names.get(t, t))), rows, list(rules))
    result: list[StandingRow] = []
    position = 1
    for group in groups:
        for team in sorted(group, key=lambda t: str(names.get(t, t))):
            row = rows[team]
            row.rank = position
            row.tied = len(group) > 1
            if row.tied:
                row.decided_by = None
            result.append(row)
        position += len(group)
    if rules:
        # Only label a tiebreaker where it actually separated teams level on the primary rule.
        everyone = set(rows)
        primary = [_metric(rules[0], r, everyone) for r in result]
        for i, row in enumerate(result):
            if row.decided_by == rules[0] or primary.count(primary[i]) == 1:
                row.decided_by = None
    return result
