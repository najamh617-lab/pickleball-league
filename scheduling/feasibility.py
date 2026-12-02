"""Can the league's settings fit the games it needs? Pure Python.

The quick formulas (games needed vs. court-slots) explain the situation to
organizers, but the verdict comes from actually running the engine, so the
feasibility screen and the generator can never disagree.

Games needed per division = R × N(N−1)/2. Three limits apply:
* court capacity: courts × slots × nights (or max games per night × nights)
* concurrency: a division with N teams can't use more than ⌊N/2⌋ courts at once
* per team: each team needs R(N−1) games, at most one per slot
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Hashable

from .engine import (
    ScheduleError,
    ScheduleParams,
    ScheduleResult,
    games_needed,
    generate_schedule,
    rounds_per_cycle,
)

MAX_SEARCH = 24


@dataclass(frozen=True)
class Fix:
    """One concrete change that makes the schedule fit."""

    kind: str  # "nights" | "courts" | "slots_per_night" | "matchups_per_pair" | "max_games_per_night"
    current: int
    suggested: int


@dataclass
class FeasibilityReport:
    feasible: bool
    team_counts: dict[Hashable, int]
    games_needed: dict[Hashable, int]
    rounds_needed: dict[Hashable, int]
    games_per_team: dict[Hashable, int]
    total_games: int
    nights: int
    court_slots_per_night: int
    nightly_capacity: int
    total_capacity: int
    max_concurrent_games: int
    problems: list[str] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)
    games_per_night: list[int] = field(default_factory=list)

    @property
    def spare_capacity(self) -> int:
        return max(self.total_capacity - self.total_games, 0)

    @property
    def busiest_night(self) -> int:
        return max(self.games_per_night, default=0)

    @property
    def rainout_covered(self) -> bool:
        """Is there enough spare room to make up one full rained-out night?"""
        return self.spare_capacity >= self.busiest_night


def _divisions(team_counts: dict[Hashable, int]) -> dict[Hashable, list[str]]:
    return {div: [f"{div}:{i}" for i in range(count)] for div, count in team_counts.items()}


def _try(team_counts, params) -> ScheduleResult | str:
    try:
        return generate_schedule(_divisions(team_counts), params)
    except ScheduleError as exc:
        return str(exc)


def check_feasibility(team_counts: dict[Hashable, int], params: ScheduleParams) -> FeasibilityReport:
    r = params.matchups_per_pair
    needed = {d: games_needed(n, r) for d, n in team_counts.items()}
    rounds = {d: r * rounds_per_cycle(n) if n >= 2 else 0 for d, n in team_counts.items()}
    per_team = {d: r * (n - 1) if n >= 2 else 0 for d, n in team_counts.items()}
    total = sum(needed.values())

    report = FeasibilityReport(
        feasible=False,
        team_counts=dict(team_counts),
        games_needed=needed,
        rounds_needed=rounds,
        games_per_team=per_team,
        total_games=total,
        nights=params.nights,
        court_slots_per_night=params.court_slots_per_night,
        nightly_capacity=params.nightly_capacity,
        total_capacity=params.nightly_capacity * params.nights,
        max_concurrent_games=sum(n // 2 for n in team_counts.values()),
    )

    if not team_counts:
        report.problems.append("Add at least one division.")
        return report
    small = [str(d) for d, n in team_counts.items() if n < 2]
    if small:
        report.problems.append(f"Each division needs at least 2 teams ({', '.join(small)} doesn't).")
        return report

    if total > report.total_capacity:
        report.problems.append(
            f"The league needs {total} games but there are only {report.total_capacity} "
            f"game spots ({report.nightly_capacity} per night × {params.nights} nights)."
        )
    max_team_slots = params.slots_per_night * params.nights
    for div, games in per_team.items():
        if games > max_team_slots:
            report.problems.append(
                f"Each team in {div} must play {games} games, but there are only "
                f"{max_team_slots} time slots in the whole league."
            )

    outcome = _try(team_counts, params)
    if isinstance(outcome, ScheduleResult):
        report.feasible = True
        report.games_per_night = outcome.games_per_night
        return report

    if not report.problems:
        report.problems.append(outcome)
    report.fixes = suggest_fixes(team_counts, params)
    return report


def _fits(team_counts, params) -> bool:
    return isinstance(_try(team_counts, params), ScheduleResult)


def suggest_fixes(team_counts: dict[Hashable, int], params: ScheduleParams) -> list[Fix]:
    """The smallest change along each lever that makes everything fit."""
    fixes: list[Fix] = []

    def search(kind, current, candidates, build):
        for value in candidates:
            if _fits(team_counts, build(value)):
                fixes.append(Fix(kind, current, value))
                return

    search(
        "nights",
        params.nights,
        range(params.nights + 1, params.nights + MAX_SEARCH + 1),
        lambda v: replace(params, nights=v),
    )
    search(
        "courts",
        len(params.court_ids),
        range(len(params.court_ids) + 1, len(params.court_ids) + 13),
        lambda v: replace(params, court_ids=tuple(range(v))),
    )
    search(
        "slots_per_night",
        params.slots_per_night,
        range(params.slots_per_night + 1, params.slots_per_night + 13),
        lambda v: replace(params, slots_per_night=v),
    )
    if params.max_games_per_night is not None and params.max_games_per_night < params.court_slots_per_night:
        search(
            "max_games_per_night",
            params.max_games_per_night,
            range(params.max_games_per_night + 1, params.court_slots_per_night + 1),
            lambda v: replace(params, max_games_per_night=v),
        )
    search(
        "matchups_per_pair",
        params.matchups_per_pair,
        range(params.matchups_per_pair - 1, 0, -1),
        lambda v: replace(params, matchups_per_pair=v),
    )
    return fixes
