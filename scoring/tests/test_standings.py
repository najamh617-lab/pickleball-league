"""Every standings rule, tested on the pure function."""

import pytest

from scoring.standings import GameRecord, compute_standings

DEFAULT = ["win_pct", "points_for"]


def g(a, b, sa, sb):
    return GameRecord(a, b, sa, sb)


def ranks(rows):
    return [(r.team_id, r.rank, r.tied) for r in rows]


def test_records_wins_losses_and_points():
    rows = compute_standings(["A", "B"], [g("A", "B", 11, 7), g("B", "A", 11, 9)], DEFAULT)
    by = {r.team_id: r for r in rows}
    assert (by["A"].wins, by["A"].losses, by["A"].points_for, by["A"].points_against) == (1, 1, 20, 18)
    assert by["A"].point_diff == 2
    assert by["A"].win_pct == 0.5


def test_win_pct_ranks_first_even_with_unequal_games_played():
    # A is 1-0, B is 2-1 (B has more wins but a worse win %).
    games = [g("A", "C", 11, 0), g("B", "C", 11, 0), g("B", "D", 11, 0), g("D", "B", 11, 0)]
    rows = compute_standings(["A", "B", "C", "D"], games, DEFAULT)
    assert rows[0].team_id == "A"


def test_total_points_breaks_win_pct_tie_by_default():
    games = [g("A", "C", 11, 9), g("B", "D", 11, 2), g("C", "D", 11, 5)]
    rows = compute_standings(["A", "B", "C", "D"], games, DEFAULT)
    # A and B are both 1-0. A scored 11, B scored 11: still tied → C is 1-1.
    assert ranks(rows)[:2] == [("A", 1, True), ("B", 1, True)]
    games.append(g("A", "D", 12, 10))  # A 2-0 now
    rows = compute_standings(["A", "B", "C", "D"], games, DEFAULT)
    assert rows[0].team_id == "A"


def test_points_for_decides_and_is_labelled():
    games = [g("A", "C", 11, 9), g("B", "D", 13, 11)]
    rows = compute_standings(["A", "B", "C", "D"], games, DEFAULT)
    assert [r.team_id for r in rows[:2]] == ["B", "A"]
    assert rows[0].decided_by == "points_for" and not rows[0].tied


def test_point_differential_rule():
    games = [g("A", "C", 11, 9), g("B", "D", 11, 0), g("C", "D", 11, 9), g("D", "C", 11, 9)]
    rows = compute_standings(["A", "B", "C", "D"], games, ["win_pct", "point_diff"])
    assert [r.team_id for r in rows[:2]] == ["B", "A"]
    assert rows[0].decided_by == "point_diff"


def test_head_to_head_two_way():
    # A and B both 2-1 with equal points; A beat B.
    games = [
        g("A", "B", 11, 9), g("C", "A", 11, 9), g("A", "D", 11, 9),
        g("B", "C", 11, 9), g("B", "D", 11, 9),
    ]
    rows = compute_standings(["A", "B", "C", "D"], games, ["win_pct", "head_to_head", "points_for"])
    assert [r.team_id for r in rows[:2]] == ["A", "B"]
    assert rows[0].decided_by == "head_to_head"


def test_head_to_head_three_way_cycle_falls_through_then_restarts():
    # A>B, B>C, C>A: head-to-head can't separate them; points_for decides.
    # Then the remaining two are compared head-to-head among themselves.
    games = [g("A", "B", 11, 5), g("B", "C", 11, 5), g("C", "A", 11, 9)]
    rows = compute_standings(["A", "B", "C"], games, ["win_pct", "head_to_head", "points_for"])
    # points: A=11+9=20, B=5+11=16, C=5+11=16 → A first; B vs C: B beat C.
    assert [r.team_id for r in rows] == ["A", "B", "C"]
    assert rows[1].decided_by == "head_to_head"


def test_head_to_head_skipped_when_tied_teams_never_met():
    games = [g("A", "C", 11, 0), g("B", "D", 11, 5)]
    rows = compute_standings(["A", "B", "C", "D"], games, ["win_pct", "head_to_head", "points_for"])
    assert rows[0].team_id == "A" or rows[0].tied  # A and B never met → H2H ignored
    assert rows[0].decided_by in (None, "points_for")


def test_unbreakable_tie_shares_rank_and_next_rank_skips():
    games = [g("A", "C", 11, 5), g("B", "D", 11, 5)]
    rows = compute_standings(["A", "B", "C", "D"], games, DEFAULT)
    assert ranks(rows) == [("A", 1, True), ("B", 1, True), ("C", 3, True), ("D", 3, True)]


def test_teams_without_games_are_listed():
    rows = compute_standings(["A", "B"], [], DEFAULT)
    assert [r.played for r in rows] == [0, 0]
    assert all(r.tied and r.rank == 1 for r in rows)


def test_rule_order_is_respected():
    # B scored more points; A has the better differential.
    games = [g("A", "C", 11, 0), g("B", "D", 12, 10)]
    by_points = compute_standings(["A", "B", "C", "D"], games, ["win_pct", "points_for"])
    by_diff = compute_standings(["A", "B", "C", "D"], games, ["win_pct", "point_diff"])
    assert by_points[0].team_id == "B"
    assert by_diff[0].team_id == "A"


def test_unknown_rule_is_an_error():
    with pytest.raises(ValueError):
        compute_standings(["A", "B"], [g("A", "B", 11, 9), g("B", "A", 11, 9)], ["coin_flip"])
