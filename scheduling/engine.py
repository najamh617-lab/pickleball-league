"""Pure-Python league scheduler. No Django imports.

Pipeline:
1. `round_robin`: circle method per division, repeated R times (one "cycle"
   per repeat). Odd team counts get a bye slot. Team A/B (serve order) flips
   every cycle. Because every cycle uses the same round order, a rematch is
   always exactly one cycle (N-1 or N rounds) later, which is the maximum
   possible spacing. Each team gets one bye per cycle, and the last bye of a
   cycle can't belong to the team with the first bye of the next one.
2. `allocate_rounds`: decide how many rounds of each division go on each
   night. Rounds stay whole (a team plays at most one game per round) and in
   order. The split balances games per team per night first, then total
   games per night, and respects court capacity and `max_games_per_night`.
3. `pack_night`: place a night's games into time slots (no team twice in a
   slot, at most one game per court) with list scheduling plus randomized
   restarts, so a seed reproduces the same schedule.
4. `assign_courts`: inside each slot, give each game the court its two teams
   have used least so far, so nobody is stuck on one court.

If steps 2–3 can't fit whole rounds into nights (typically few courts and
big divisions: on 2 courts an 8-team round fills 2 slots, so two of them
can't share a 3-slot night), `pack_season` places single games across the
whole season instead. It keeps the same hard rules, still spreads each
team's games over the nights, and only runs when the round-based plan
fails, so it never changes a schedule that already fits.

Everything raises `ScheduleError` with a human-readable reason instead of
silently dropping games.
"""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Hashable, Iterable, Sequence

TeamId = Hashable
DivisionId = Hashable
CourtId = Hashable

PACK_ATTEMPTS = 40


class ScheduleError(Exception):
    """The requested schedule can't be built. The message is shown to organizers."""


# --------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Pairing:
    division_id: DivisionId
    cycle: int
    round_number: int
    team_a: TeamId
    team_b: TeamId


@dataclass(frozen=True)
class Round:
    division_id: DivisionId
    cycle: int
    round_number: int
    pairings: tuple[Pairing, ...]
    bye: TeamId | None = None


@dataclass(frozen=True)
class ScheduleParams:
    nights: int
    slots_per_night: int
    court_ids: tuple[CourtId, ...]
    matchups_per_pair: int = 1
    max_games_per_night: int | None = None
    seed: int = 0

    @property
    def court_slots_per_night(self) -> int:
        return len(self.court_ids) * self.slots_per_night

    @property
    def nightly_capacity(self) -> int:
        cap = self.court_slots_per_night
        if self.max_games_per_night is not None:
            cap = min(cap, self.max_games_per_night)
        return cap


@dataclass(frozen=True)
class ScheduledGame:
    division_id: DivisionId
    cycle: int
    round_number: int
    team_a: TeamId
    team_b: TeamId
    night_index: int
    slot_index: int
    court_id: CourtId


@dataclass(frozen=True)
class ScheduledBye:
    division_id: DivisionId
    team_id: TeamId
    cycle: int
    round_number: int
    night_index: int


@dataclass
class ScheduleResult:
    games: list[ScheduledGame]
    byes: list[ScheduledBye]
    games_per_night: list[int] = field(default_factory=list)

    @property
    def busiest_night(self) -> int:
        return max(self.games_per_night, default=0)


# --------------------------------------------------------------------------
# 1. Round robin (circle method)
# --------------------------------------------------------------------------


def rounds_per_cycle(team_count: int) -> int:
    return team_count if team_count % 2 else team_count - 1


def games_needed(team_count: int, matchups_per_pair: int) -> int:
    return matchups_per_pair * team_count * (team_count - 1) // 2


def round_robin(
    division_id: DivisionId,
    teams: Sequence[TeamId],
    cycles: int = 1,
    seed: int = 0,
) -> list[Round]:
    """All rounds for one division, `cycles` full round-robins in a row."""
    if len(teams) < 2:
        raise ScheduleError("A division needs at least 2 teams to be scheduled.")
    if len(set(teams)) != len(teams):
        raise ScheduleError("Duplicate team in division.")

    order: list[TeamId | None] = list(teams)
    if seed:
        random.Random(seed).shuffle(order)
    if len(order) % 2:
        order.append(None)  # bye marker
    n = len(order)

    base_rounds: list[tuple[list[tuple[TeamId, TeamId]], TeamId | None]] = []
    fixed, rest = order[0], order[1:]
    for r in range(n - 1):
        arrangement = [fixed, *rest]
        pairs: list[tuple[TeamId, TeamId]] = []
        bye = None
        for i in range(n // 2):
            x, y = arrangement[i], arrangement[n - 1 - i]
            if x is None or y is None:
                bye = y if x is None else x
                continue
            pairs.append((x, y))
        base_rounds.append((pairs, bye))
        rest = [rest[-1], *rest[:-1]]

    # Orient each pair so the team with fewer first serves so far serves first.
    first_serves: dict[TeamId, int] = defaultdict(int)
    for pairs, _ in base_rounds:
        for i, (a, b) in enumerate(pairs):
            if first_serves[b] < first_serves[a]:
                a, b = b, a
                pairs[i] = (a, b)
            first_serves[a] += 1

    rounds: list[Round] = []
    for cycle in range(1, cycles + 1):
        flip = cycle % 2 == 0
        for number, (pairs, bye) in enumerate(base_rounds, start=1):
            rounds.append(
                Round(
                    division_id=division_id,
                    cycle=cycle,
                    round_number=number,
                    pairings=tuple(
                        Pairing(division_id, cycle, number, b if flip else a, a if flip else b)
                        for a, b in pairs
                    ),
                    bye=bye,
                )
            )
    return rounds


# --------------------------------------------------------------------------
# 2. Rounds -> nights
# --------------------------------------------------------------------------


def allocate_rounds(
    division_rounds: dict[DivisionId, list[Round]],
    params: ScheduleParams,
) -> dict[DivisionId, list[int]]:
    """Night index for every round, per division (same order as the rounds)."""
    if params.nights < 1:
        raise ScheduleError("The league has no play nights in its time frame.")
    if params.slots_per_night < 1 or not params.court_ids:
        raise ScheduleError("The league needs at least one court and one time slot per night.")

    # Bigger rounds first: they're the hardest to fit.
    ordered = sorted(
        division_rounds.items(),
        key=lambda item: -max((len(r.pairings) for r in item[1]), default=0),
    )
    # Fairness first (each team's games spread evenly over nights); if that
    # can't fit a tight nightly cap, fall back to filling the emptiest night.
    strategies = (
        lambda counts, load, n: (counts[n], load[n], n),
        lambda counts, load, n: (load[n], counts[n], n),
    )
    for orders in (ordered, list(reversed(ordered))):
        for key in strategies:
            result = _allocate(orders, params, key)
            if result is not None:
                return result
    # Last resort for tight caps: a budgeted backtracking search.
    result = _allocate_search(ordered, params)
    if result is not None:
        return result
    raise ScheduleError(
        "Not enough room: the games don't fit into the available nights, courts and time slots."
    )


def _allocate(ordered, params, key):
    capacity = params.nightly_capacity
    load = [0] * params.nights
    result: dict[DivisionId, list[int]] = {}
    for division_id, rounds in ordered:
        counts = [0] * params.nights
        for rnd in rounds:
            size = len(rnd.pairings)
            candidates = [
                n
                for n in range(params.nights)
                if counts[n] < params.slots_per_night and load[n] + size <= capacity
            ]
            if not candidates:
                return None
            night = min(candidates, key=lambda n: key(counts, load, n))
            counts[night] += 1
            load[night] += size
        # Rounds stay in order: the first counts[0] rounds go on night 0, etc.
        nights: list[int] = []
        for night, count in enumerate(counts):
            nights.extend([night] * count)
        result[division_id] = nights
    return result


def _allocate_search(ordered, params, budget: int = 50_000):
    capacity = params.nightly_capacity
    items = [(div, len(rnd.pairings)) for div, rounds in ordered for rnd in rounds]
    counts = {div: [0] * params.nights for div, _ in ordered}
    load = [0] * params.nights
    remaining_games = [0] * (len(items) + 1)
    for i in range(len(items) - 1, -1, -1):
        remaining_games[i] = remaining_games[i + 1] + items[i][1]
    nodes = 0

    def dfs(i: int) -> bool:
        nonlocal nodes
        nodes += 1
        if nodes > budget:
            return False
        if i == len(items):
            return True
        if remaining_games[i] > sum(capacity - x for x in load):
            return False
        div, size = items[i]
        c = counts[div]
        tried_states = set()
        for n in sorted(range(params.nights), key=lambda n: (c[n], load[n], n)):
            if c[n] >= params.slots_per_night or load[n] + size > capacity:
                continue
            state = (c[n], load[n])  # nights in the same state are interchangeable
            if state in tried_states:
                continue
            tried_states.add(state)
            c[n] += 1
            load[n] += size
            if dfs(i + 1):
                return True
            c[n] -= 1
            load[n] -= size
        return False

    if not dfs(0):
        return None
    result = {}
    for div, c in counts.items():
        nights: list[int] = []
        for night, count in enumerate(c):
            nights.extend([night] * count)
        result[div] = nights
    return result


# --------------------------------------------------------------------------
# 3. Night -> time slots
# --------------------------------------------------------------------------


@dataclass
class _NightGame:
    pairing: Pairing
    seq: int  # position of this round within the night for its division
    tail: int  # rounds of this division still to come after this one tonight


def pack_night(
    night_games: list[_NightGame],
    slots: int,
    courts: int,
    rng: random.Random,
    attempts: int = PACK_ATTEMPTS,
) -> list[tuple[Pairing, int]] | None:
    """Slot index for each game, or None if no attempt fit."""
    if not night_games:
        return []
    for attempt in range(attempts):
        enforce_order = attempt < attempts // 2  # relax round order on later tries
        placed = _try_pack(night_games, slots, courts, rng, enforce_order, randomize=attempt > 0)
        if placed is not None:
            return placed
    return None


def _try_pack(night_games, slots, courts, rng, enforce_order, randomize):
    remaining = list(night_games)
    # Next round each team is allowed to play (keeps a team's games in round order).
    next_seq: dict[TeamId, int] = defaultdict(int)
    team_rounds: dict[TeamId, list[int]] = defaultdict(list)
    for g in night_games:
        team_rounds[g.pairing.team_a].append(g.seq)
        team_rounds[g.pairing.team_b].append(g.seq)
    for rounds in team_rounds.values():
        rounds.sort()

    def team_ready(team, seq):
        if not enforce_order:
            return True
        rounds = team_rounds[team]
        return rounds[next_seq[team]] == seq

    result: list[tuple[Pairing, int]] = []
    for slot in range(slots):
        if not remaining:
            break
        busy: set[TeamId] = set()
        if randomize:
            rng.shuffle(remaining)
        # Longest remaining chain first (critical path), then earliest round.
        remaining.sort(key=lambda g: (-g.tail, g.seq))
        chosen: list[_NightGame] = []
        for g in remaining:
            if len(chosen) == courts:
                break
            a, b = g.pairing.team_a, g.pairing.team_b
            if a in busy or b in busy:
                continue
            if not (team_ready(a, g.seq) and team_ready(b, g.seq)):
                continue
            chosen.append(g)
            busy.update((a, b))
        for g in chosen:
            remaining.remove(g)
            next_seq[g.pairing.team_a] += 1
            next_seq[g.pairing.team_b] += 1
            result.append((g.pairing, slot))
    return None if remaining else result


# --------------------------------------------------------------------------
# 4. Courts
# --------------------------------------------------------------------------


def assign_courts(
    slot_games: list[Pairing],
    court_ids: Sequence[CourtId],
    usage: dict[tuple[TeamId, CourtId], int],
    rotation: int,
) -> list[tuple[Pairing, CourtId]]:
    """Give each game a free court, minimizing how often its teams used that court.

    Courts fill from the front (Court 1, 2, …) so spare capacity is always on
    the last courts, but the tie-break rotates so ties don't always land on Court 1.
    """
    if len(slot_games) > len(court_ids):
        raise ScheduleError("More games than courts in a time slot.")
    in_use = list(court_ids[: len(slot_games)])
    k = len(in_use)
    assigned: list[tuple[Pairing, CourtId]] = []
    # Most "court-constrained" games pick first.
    games = sorted(
        slot_games,
        key=lambda p: -max(usage[(p.team_a, c)] + usage[(p.team_b, c)] for c in in_use),
    )
    free = list(in_use)
    for pairing in games:
        court = min(
            free,
            key=lambda c: (
                usage[(pairing.team_a, c)] + usage[(pairing.team_b, c)],
                (in_use.index(c) - rotation) % k,
            ),
        )
        free.remove(court)
        usage[(pairing.team_a, court)] += 1
        usage[(pairing.team_b, court)] += 1
        assigned.append((pairing, court))
    return assigned


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------


def generate_schedule(
    divisions: dict[DivisionId, Sequence[TeamId]],
    params: ScheduleParams,
) -> ScheduleResult:
    """Build a full league schedule or raise ScheduleError explaining why not."""
    if not divisions:
        raise ScheduleError("Add at least one division first.")
    all_teams = [t for teams in divisions.values() for t in teams]
    if len(set(all_teams)) != len(all_teams):
        raise ScheduleError("A team can't be in two divisions.")

    division_rounds = {
        div: round_robin(div, teams, params.matchups_per_pair, seed=params.seed)
        for div, teams in divisions.items()
    }
    if params.nights >= 1 and params.slots_per_night >= 1 and params.court_ids:
        problem = capacity_problem({div: len(teams) for div, teams in divisions.items()}, params)
        if problem:
            raise ScheduleError(problem)
    try:
        slotted = _slot_by_rounds(division_rounds, params, random.Random(params.seed))
    except ScheduleError as round_error:
        if params.nights < 1 or params.slots_per_night < 1 or not params.court_ids:
            raise
        slotted = pack_season(division_rounds, params, random.Random(params.seed))
        if slotted is None:
            raise ScheduleError(
                "Not enough room: the games don't fit into the available nights, courts and "
                "time slots without a team playing twice at once."
            ) from round_error

    # A bye belongs to the night its round starts on.
    round_night: dict[tuple[DivisionId, int, int], int] = {}
    for pairing, night, _slot in slotted:
        key = (pairing.division_id, pairing.cycle, pairing.round_number)
        round_night[key] = min(night, round_night.get(key, night))
    byes = [
        ScheduledBye(div, rnd.bye, rnd.cycle, rnd.round_number, round_night[(div, rnd.cycle, rnd.round_number)])
        for div, rounds in division_rounds.items()
        for rnd in rounds
        if rnd.bye is not None
    ]

    by_slot: dict[tuple[int, int], list[Pairing]] = defaultdict(list)
    for pairing, night, slot in slotted:
        by_slot[(night, slot)].append(pairing)
    usage: dict[tuple[TeamId, CourtId], int] = defaultdict(int)
    games: list[ScheduledGame] = []
    for rotation, (night, slot) in enumerate(sorted(by_slot)):
        for pairing, court in assign_courts(by_slot[(night, slot)], params.court_ids, usage, rotation):
            games.append(
                ScheduledGame(
                    division_id=pairing.division_id,
                    cycle=pairing.cycle,
                    round_number=pairing.round_number,
                    team_a=pairing.team_a,
                    team_b=pairing.team_b,
                    night_index=night,
                    slot_index=slot,
                    court_id=court,
                )
            )

    per_night = Counter(night for _pairing, night, _slot in slotted)
    games.sort(key=lambda g: (g.night_index, g.slot_index, params.court_ids.index(g.court_id)))
    return ScheduleResult(
        games=games, byes=byes, games_per_night=[per_night[n] for n in range(params.nights)]
    )


def capacity_problem(team_counts: dict[DivisionId, int], params: ScheduleParams) -> str | None:
    """A reason the games can't possibly fit, from arithmetic alone, or None.

    Every check is a necessary condition, so a None here doesn't promise a
    schedule, but a message is always right. It lets hopeless settings fail
    instantly instead of after a full search (the feasibility fix search
    tries many of them).
    """
    r = params.matchups_per_pair
    total_slots = params.nights * params.slots_per_night
    total = sum(games_needed(n, r) for n in team_counts.values())
    if total > params.nightly_capacity * params.nights:
        return (
            f"Not enough room: the league needs {total} games but the time frame only "
            f"has {params.nightly_capacity * params.nights} game spots."
        )
    # Messages name divisions by size: callers may key them by database id.
    for n in sorted(set(team_counts.values()), reverse=True):
        if r * (n - 1) > total_slots:
            return (
                f"Not enough room: each team in the {n}-team division must play "
                f"{r * (n - 1)} games, but the league only has {total_slots} time slots."
            )
        if games_needed(n, r) > (n // 2) * total_slots:
            return (
                f"Not enough room: the {n}-team division needs {games_needed(n, r)} games, but "
                f"only {n // 2} can be played at once, so {total_slots} time slots aren't enough."
            )
    return None


def _slot_by_rounds(division_rounds, params, rng) -> list[tuple[Pairing, int, int]]:
    """Preferred plan: whole rounds per night, then slots within each night."""
    allocation = allocate_rounds(division_rounds, params)

    # Group games by night, remembering each round's position within the night.
    per_night: list[list[_NightGame]] = [[] for _ in range(params.nights)]
    for div, rounds in division_rounds.items():
        nights = allocation[div]
        tonight_counts: dict[int, int] = defaultdict(int)
        for night in nights:
            tonight_counts[night] += 1
        seen: dict[int, int] = defaultdict(int)
        for rnd, night in zip(rounds, nights):
            seq = seen[night]
            seen[night] += 1
            tail = tonight_counts[night] - seq - 1
            for pairing in rnd.pairings:
                per_night[night].append(_NightGame(pairing, seq, tail))

    slotted: list[tuple[Pairing, int, int]] = []
    for night, night_games in enumerate(per_night):
        night_games.sort(key=lambda g: (str(g.pairing.division_id), g.seq, str(g.pairing.team_a)))
        packed = pack_night(night_games, params.slots_per_night, len(params.court_ids), rng)
        if packed is None:
            raise ScheduleError(
                f"Night {night + 1} has {len(night_games)} games that can't be arranged into "
                f"{params.slots_per_night} time slots on {len(params.court_ids)} courts without "
                "a team playing twice at once."
            )
        slotted.extend((pairing, night, slot) for pairing, slot in packed)
    return slotted


# --------------------------------------------------------------------------
# Fallback: single games across the season
# --------------------------------------------------------------------------


def pack_season(
    division_rounds: dict[DivisionId, list[Round]],
    params: ScheduleParams,
    rng: random.Random,
    attempts: int = PACK_ATTEMPTS,
) -> list[tuple[Pairing, int, int]] | None:
    """(pairing, night, slot) for every game, or None if no attempt fit.

    Used only when whole rounds don't fit into nights. Games are placed slot
    by slot through the season. Hard rules are the same as the round plan:
    no team twice in a slot, one game per court, the nightly cap, and a
    pair's rematch never before their previous meeting. The first half of
    the attempts also hold each night and each team to its fair share of
    what's left, so games spread over the season instead of piling up early.
    """
    games: list[tuple[float, Pairing]] = []
    for rounds in division_rounds.values():
        for position, rnd in enumerate(rounds):
            games.extend((position / len(rounds), pairing) for pairing in rnd.pairings)
    for attempt in range(attempts):
        placed = _try_season(games, params, rng if attempt else None, balance=attempt < attempts // 2)
        if placed is not None:
            return placed
    return None


def _try_season(games, params, rng, balance):
    remaining = list(games)
    if rng is not None:
        rng.shuffle(remaining)
    left: Counter = Counter()
    for _position, pairing in remaining:
        left[pairing.team_a] += 1
        left[pairing.team_b] += 1
    met: Counter = Counter()  # meetings placed so far, per pair
    courts = len(params.court_ids)
    placed: list[tuple[Pairing, int, int]] = []

    for night in range(params.nights):
        nights_left = params.nights - night
        cap = params.nightly_capacity
        share: dict[TeamId, int] = {}
        if balance:
            cap = min(cap, math.ceil(len(remaining) / nights_left))
            share = {team: math.ceil(count / nights_left) for team, count in left.items()}
        tonight: Counter = Counter()
        load = 0
        for slot in range(params.slots_per_night):
            if not remaining or load >= cap:
                break
            # Teams with the most games left go first (they're the bottleneck),
            # then earlier rounds, which keeps rematches spread out.
            remaining.sort(key=lambda g: (-max(left[g[1].team_a], left[g[1].team_b]), g[0]))
            busy: set[TeamId] = set()
            chosen = []
            for game in remaining:
                if len(chosen) == courts or load + len(chosen) >= cap:
                    break
                pairing = game[1]
                a, b = pairing.team_a, pairing.team_b
                if a in busy or b in busy:
                    continue
                if met[frozenset((a, b))] != pairing.cycle - 1:
                    continue  # the previous meeting of this pair isn't placed yet
                if balance and (tonight[a] >= share[a] or tonight[b] >= share[b]):
                    continue
                chosen.append(game)
                busy.update((a, b))
            for game in chosen:
                pairing = game[1]
                remaining.remove(game)
                for team in (pairing.team_a, pairing.team_b):
                    left[team] -= 1
                    tonight[team] += 1
                met[frozenset((pairing.team_a, pairing.team_b))] += 1
                placed.append((pairing, night, slot))
            load += len(chosen)
    return None if remaining else placed


# --------------------------------------------------------------------------
# Rain-out make-ups
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    night_index: int
    slot_index: int
    court_id: CourtId


@dataclass(frozen=True)
class MakeupGame:
    key: Hashable
    team_a: TeamId
    team_b: TeamId


def place_makeups(
    games: Iterable[MakeupGame],
    free_cells: Sequence[Cell],
    busy: dict[tuple[int, int], set[TeamId]],
) -> tuple[dict[Hashable, Cell], list[MakeupGame]]:
    """Put each game in the earliest free (night, slot, court) where neither team plays.

    `busy[(night, slot)]` is the set of teams already playing in that slot.
    Returns (placements by game key, games that couldn't be placed).
    """
    busy = {k: set(v) for k, v in busy.items()}
    cells = sorted(free_cells, key=lambda c: (c.night_index, c.slot_index))
    used: set[Cell] = set()
    placements: dict[Hashable, Cell] = {}
    unplaced: list[MakeupGame] = []
    for game in games:
        for cell in cells:
            if cell in used:
                continue
            slot_busy = busy.setdefault((cell.night_index, cell.slot_index), set())
            if game.team_a in slot_busy or game.team_b in slot_busy:
                continue
            used.add(cell)
            slot_busy.update((game.team_a, game.team_b))
            placements[game.key] = cell
            break
        else:
            unplaced.append(game)
    return placements, unplaced


def lower_bound_slots(games: int, courts: int) -> int:
    return math.ceil(games / courts) if courts else 0
