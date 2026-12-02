"""Unit tests for the pure scheduling engine (no database)."""

import random
from collections import Counter, defaultdict
from itertools import combinations
from unittest import mock

import pytest

from scheduling import engine
from scheduling.engine import (
    Cell,
    MakeupGame,
    ScheduleError,
    ScheduleParams,
    capacity_problem,
    generate_schedule,
    place_makeups,
    round_robin,
)


def teams(prefix, n):
    return [f"{prefix}{i}" for i in range(1, n + 1)]


def params(**overrides):
    base = dict(nights=4, slots_per_night=6, court_ids=("C1", "C2", "C3", "C4"), matchups_per_pair=1, seed=7)
    base.update(overrides)
    return ScheduleParams(**base)


SEED_LEAGUE = {"A": teams("a", 7), "B": teams("b", 8)}


# --- Invariants checked for every generated schedule ----------------------


def assert_valid(result, divisions, p):
    games = result.games
    # Exactly R meetings for every pair, never across divisions.
    for div, members in divisions.items():
        meetings = Counter(
            frozenset((g.team_a, g.team_b)) for g in games if g.division_id == div
        )
        for a, b in combinations(members, 2):
            assert meetings[frozenset((a, b))] == p.matchups_per_pair, (a, b)
        assert sum(meetings.values()) == p.matchups_per_pair * len(members) * (len(members) - 1) // 2
    # No team twice in a slot; one game per court per slot; within bounds.
    slot_teams = defaultdict(list)
    cells = Counter()
    for g in games:
        slot_teams[(g.night_index, g.slot_index)] += [g.team_a, g.team_b]
        cells[(g.night_index, g.slot_index, g.court_id)] += 1
        assert 0 <= g.night_index < p.nights
        assert 0 <= g.slot_index < p.slots_per_night
        assert g.court_id in p.court_ids
        assert g.team_a != g.team_b
    for slot, playing in slot_teams.items():
        assert len(playing) == len(set(playing)), f"team plays twice in {slot}"
    assert max(cells.values()) == 1
    # Nightly cap respected.
    per_night = Counter(g.night_index for g in games)
    assert max(per_night.values()) <= p.nightly_capacity


# --- Round robin -----------------------------------------------------------


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6, 7, 8, 9, 12])
def test_round_robin_each_pair_meets_once_per_cycle(n):
    rounds = round_robin("D", teams("t", n), cycles=1)
    pairs = [frozenset((p.team_a, p.team_b)) for r in rounds for p in r.pairings]
    assert len(pairs) == len(set(pairs)) == n * (n - 1) // 2
    for rnd in rounds:  # nobody twice in a round
        playing = [t for p in rnd.pairings for t in (p.team_a, p.team_b)]
        assert len(playing) == len(set(playing))


@pytest.mark.parametrize("n", [3, 5, 7, 9])
@pytest.mark.parametrize("cycles", [1, 2, 3])
def test_odd_teams_get_even_byes_never_back_to_back(n, cycles):
    rounds = round_robin("D", teams("t", n), cycles=cycles)
    byes = [r.bye for r in rounds]
    assert None not in byes
    assert Counter(byes) == {t: cycles for t in teams("t", n)}
    assert all(a != b for a, b in zip(byes, byes[1:]))


def test_even_teams_have_no_byes():
    assert all(r.bye is None for r in round_robin("D", teams("t", 8), cycles=2))


def test_serve_order_flips_between_cycles_and_rematches_are_maximally_spaced():
    rounds = round_robin("D", teams("t", 6), cycles=2)
    per_cycle = len(rounds) // 2
    first = {frozenset((p.team_a, p.team_b)): (i, p) for i, r in enumerate(rounds[:per_cycle]) for p in r.pairings}
    for j, rnd in enumerate(rounds[per_cycle:], start=per_cycle):
        for p in rnd.pairings:
            i, original = first[frozenset((p.team_a, p.team_b))]
            assert j - i == per_cycle  # rematch exactly one full cycle later
            assert (p.team_a, p.team_b) == (original.team_b, original.team_a)


def test_serve_order_is_roughly_balanced_within_a_cycle():
    rounds = round_robin("D", teams("t", 8), cycles=1)
    first_serves = Counter(p.team_a for r in rounds for p in r.pairings)
    assert max(first_serves.values()) - min(first_serves[t] for t in teams("t", 8)) <= 1


def test_division_needs_two_teams():
    with pytest.raises(ScheduleError, match="at least 2 teams"):
        round_robin("D", ["solo"])


# --- Full schedules --------------------------------------------------------


@pytest.mark.parametrize("r", [1, 2, 3])
def test_seed_league_schedules_for_r_1_2_3(r):
    p = params(matchups_per_pair=r, slots_per_night=6 * r)
    result = generate_schedule(SEED_LEAGUE, p)
    assert_valid(result, SEED_LEAGUE, p)
    assert len(result.games) == 49 * r


@pytest.mark.parametrize("sizes", [(3,), (5,), (7, 8), (5, 9), (2, 3, 4), (11,), (6, 6, 6)])
@pytest.mark.parametrize("r", [1, 2])
def test_many_shapes_are_valid(sizes, r):
    divisions = {f"D{i}": teams(f"d{i}-", n) for i, n in enumerate(sizes)}
    p = params(nights=6, slots_per_night=8, matchups_per_pair=r)
    result = generate_schedule(divisions, p)
    assert_valid(result, divisions, p)


def test_odd_division_byes_are_recorded_with_nights():
    result = generate_schedule(SEED_LEAGUE, params())
    byes = [b for b in result.byes if b.division_id == "A"]
    assert Counter(b.team_id for b in byes) == {t: 1 for t in SEED_LEAGUE["A"]}
    assert not [b for b in result.byes if b.division_id == "B"]
    for bye in byes:  # the team really doesn't play in that round
        assert not [
            g for g in result.games
            if g.cycle == bye.cycle and g.round_number == bye.round_number and bye.team_id in (g.team_a, g.team_b)
        ]


@pytest.mark.parametrize("r", [1, 2])
def test_games_per_team_per_night_are_balanced(r):
    p = params(matchups_per_pair=r, slots_per_night=12)
    result = generate_schedule(SEED_LEAGUE, p)
    rounds_on_night = defaultdict(set)
    per_team_night = Counter()
    for g in result.games:
        rounds_on_night[(g.division_id, g.night_index)].add((g.cycle, g.round_number))
        per_team_night[(g.team_a, g.night_index)] += 1
        per_team_night[(g.team_b, g.night_index)] += 1
    byes_on_night = Counter((b.team_id, b.night_index) for b in result.byes)
    for div, members in SEED_LEAGUE.items():
        # Each division's rounds are spread within one round per night...
        counts = [len(rounds_on_night[(div, n)]) for n in range(p.nights)]
        assert max(counts) - min(counts) <= 1, (div, counts)
        # ...and every team plays every round that night except its bye.
        for team in members:
            for n in range(p.nights):
                expected = counts[n] - byes_on_night[(team, n)]
                assert per_team_night[(team, n)] == expected, (team, n)


def test_total_games_per_night_are_balanced():
    result = generate_schedule(SEED_LEAGUE, params())
    assert sum(result.games_per_night) == 49
    assert max(result.games_per_night) - min(result.games_per_night) <= 4  # one round's worth


def test_courts_rotate_so_no_team_is_stuck_on_one_court():
    result = generate_schedule(SEED_LEAGUE, params(matchups_per_pair=2, slots_per_night=12))
    usage = defaultdict(Counter)
    for g in result.games:
        usage[g.team_a][g.court_id] += 1
        usage[g.team_b][g.court_id] += 1
    for team, courts in usage.items():
        total = sum(courts.values())
        assert max(courts.values()) <= total // 2, (team, courts)
        assert len(courts) >= 3, (team, courts)


def test_courts_fill_from_the_front_in_each_slot():
    result = generate_schedule({"A": teams("a", 3)}, params(nights=1, slots_per_night=3))
    assert {g.court_id for g in result.games} == {"C1"}


def test_divisions_share_courts_without_collisions():
    p = params(court_ids=("C1", "C2"), slots_per_night=12)
    result = generate_schedule(SEED_LEAGUE, p)
    assert_valid(result, SEED_LEAGUE, p)


@pytest.mark.parametrize("cap", [13, 14, 16])
def test_max_games_per_night_is_respected(cap):
    p = params(max_games_per_night=cap)
    result = generate_schedule(SEED_LEAGUE, p)
    assert_valid(result, SEED_LEAGUE, p)
    assert max(result.games_per_night) <= cap


def test_same_seed_same_schedule_different_seed_differs():
    a = generate_schedule(SEED_LEAGUE, params(seed=1))
    b = generate_schedule(SEED_LEAGUE, params(seed=1))
    c = generate_schedule(SEED_LEAGUE, params(seed=2))
    assert a.games == b.games
    assert a.games != c.games


def test_too_few_courts_raises_with_reason():
    with pytest.raises(ScheduleError, match="needs 49 games but the time frame only has 16 game spots"):
        generate_schedule(SEED_LEAGUE, params(court_ids=("C1",), slots_per_night=4))


# --- Fallback: rounds split across nights ---------------------------------

# Leagues with room to spare that whole rounds can't fill. Example: 12 teams,
# 4 courts, 4 slots: each 6-game round takes 2 slots, so a night holds 2
# rounds, 5 nights hold 10, and a round robin needs 11. 66 games, 80 spots.
SPLIT_ROUND_CASES = [
    ({"A": 12}, dict(nights=5, slots_per_night=4, court_ids=("C1", "C2", "C3", "C4")), 1),
    ({"A": 8}, dict(nights=6, slots_per_night=3, court_ids=("C1", "C2")), 1),
    ({"A": 9}, dict(nights=8, slots_per_night=3, court_ids=("C1", "C2")), 1),
    ({"A": 7, "B": 11}, dict(nights=10, slots_per_night=3, court_ids=("C1", "C2", "C3")), 1),
    ({"A": 12}, dict(nights=10, slots_per_night=4, court_ids=("C1", "C2", "C3", "C4")), 2),
]


def _league(sizes):
    return {div: teams(f"{div.lower()}", n) for div, n in sizes.items()}


@pytest.mark.parametrize(("sizes", "kwargs", "r"), SPLIT_ROUND_CASES)
def test_fits_when_only_split_rounds_fit(sizes, kwargs, r):
    divisions = _league(sizes)
    p = ScheduleParams(matchups_per_pair=r, seed=3, **kwargs)
    with pytest.raises(ScheduleError):  # the round-based plan alone can't do it...
        engine._slot_by_rounds(
            {d: round_robin(d, t, r, seed=3) for d, t in divisions.items()}, p, random.Random(3)
        )
    result = generate_schedule(divisions, p)  # ...but the league still gets a schedule
    assert_valid(result, divisions, p)


@pytest.mark.parametrize(("sizes", "kwargs", "r"), SPLIT_ROUND_CASES)
def test_split_round_schedules_stay_balanced(sizes, kwargs, r):
    divisions = _league(sizes)
    p = ScheduleParams(matchups_per_pair=r, seed=3, **kwargs)
    result = generate_schedule(divisions, p)

    assert max(result.games_per_night) - min(result.games_per_night) <= 1
    per_team_night = defaultdict(Counter)
    for g in result.games:
        per_team_night[g.team_a][g.night_index] += 1
        per_team_night[g.team_b][g.night_index] += 1
    for team, nights in per_team_night.items():
        counts = [nights[n] for n in range(p.nights)]
        assert max(counts) - min(counts) <= 2, (team, counts)


def test_split_round_rematches_come_after_the_first_meeting():
    divisions = _league({"A": 12})
    p = ScheduleParams(nights=10, slots_per_night=4, court_ids=("C1", "C2", "C3", "C4"), matchups_per_pair=2)
    result = generate_schedule(divisions, p)
    when = defaultdict(dict)
    for g in result.games:
        when[frozenset((g.team_a, g.team_b))][g.cycle] = (g.night_index, g.slot_index)
    for pair, by_cycle in when.items():
        assert by_cycle[1] < by_cycle[2], pair


def test_split_round_byes_are_on_a_real_night():
    divisions = _league({"A": 9})
    p = ScheduleParams(nights=8, slots_per_night=3, court_ids=("C1", "C2"))
    result = generate_schedule(divisions, p)
    assert Counter(b.team_id for b in result.byes) == {t: 1 for t in divisions["A"]}
    assert all(0 <= b.night_index < p.nights for b in result.byes)


def test_round_plan_is_used_whenever_it_fits():
    with mock.patch.object(engine, "pack_season", side_effect=AssertionError("fallback used")):
        generate_schedule(SEED_LEAGUE, params())


# --- Capacity arithmetic ---------------------------------------------------


def test_concurrency_limit_is_explained():
    # 5 teams: only 2 games at once, so 4 slots hold 8 of the 10 games.
    p = params(nights=4, slots_per_night=1, court_ids=tuple(f"C{i}" for i in range(5)))
    assert "only 2 can be played at once" in capacity_problem({"A": 5}, p)
    with pytest.raises(ScheduleError, match="only 2 can be played at once"):
        generate_schedule({"A": teams("a", 5)}, p)


def test_per_team_limit_message_names_division_by_size():
    p = params(nights=1, slots_per_night=5, court_ids=tuple(f"C{i}" for i in range(8)))
    message = capacity_problem({17: 8}, p)  # 40 spots for 28 games, but 7 games each in 5 slots
    assert "8-team division must play 7 games" in message
    assert "17" not in message  # database ids never reach organizers


def test_capacity_check_passes_a_league_that_fits():
    assert capacity_problem({"A": 7, "B": 8}, params()) is None


# --- Randomized property check --------------------------------------------


def test_random_leagues_never_break_the_rules():
    """400 random leagues: every schedule produced obeys every hard rule,
    and every refusal comes with a reason. Seeded, so failures reproduce."""
    rng = random.Random(2026)
    built = 0
    for _ in range(400):
        divisions = {
            f"D{k}": teams(f"d{k}-", rng.randint(2, 12)) for k in range(rng.choice([1, 2, 3]))
        }
        p = ScheduleParams(
            nights=rng.randint(1, 10),
            slots_per_night=rng.randint(1, 8),
            court_ids=tuple(f"C{i}" for i in range(rng.randint(1, 8))),
            matchups_per_pair=rng.choice([1, 1, 2, 3]),
            max_games_per_night=rng.choice([None, None, rng.randint(1, 40)]),
            seed=rng.randint(0, 999),
        )
        try:
            result = generate_schedule(divisions, p)
        except ScheduleError as exc:
            assert str(exc)
            continue
        built += 1
        assert_valid(result, divisions, p)
        for div, members in divisions.items():
            byes = [b.team_id for b in sorted(result.byes, key=lambda b: (b.cycle, b.round_number)) if b.division_id == div]
            assert all(a != b for a, b in zip(byes, byes[1:])), "back-to-back byes"
    assert built > 150  # the sample really exercises the scheduler


def test_team_in_two_divisions_is_rejected():
    with pytest.raises(ScheduleError, match="two divisions"):
        generate_schedule({"A": ["x", "y"], "B": ["x", "z"]}, params())


def test_no_nights_raises():
    with pytest.raises(ScheduleError, match="no play nights"):
        generate_schedule(SEED_LEAGUE, params(nights=0))


# --- Make-ups --------------------------------------------------------------


def test_makeups_go_to_earliest_free_cell_without_double_booking():
    games = [MakeupGame(1, "a", "b"), MakeupGame(2, "a", "c"), MakeupGame(3, "d", "e")]
    free = [Cell(1, 0, "C3"), Cell(1, 0, "C4"), Cell(1, 1, "C4")]
    busy = {(1, 0): {"e"}}
    placements, unplaced = place_makeups(games, free, busy)
    assert placements[1] == Cell(1, 0, "C3")
    assert placements[2] == Cell(1, 1, "C4")  # 'a' already busy in slot 0
    assert unplaced == [games[2]]  # 'e' busy in slot 0; slot 1 cell taken


def test_makeups_with_no_room():
    placements, unplaced = place_makeups([MakeupGame(1, "a", "b")], [], {})
    assert placements == {} and len(unplaced) == 1
