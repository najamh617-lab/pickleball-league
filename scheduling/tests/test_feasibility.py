from dataclasses import replace

from scheduling.engine import ScheduleParams
from scheduling.feasibility import check_feasibility


def params(**overrides):
    base = dict(nights=4, slots_per_night=6, court_ids=("C1", "C2", "C3", "C4"), matchups_per_pair=1)
    base.update(overrides)
    return ScheduleParams(**base)


SEED = {"3.0–3.5": 7, "4.0+": 8}


def test_seed_league_is_feasible_with_numbers():
    report = check_feasibility(SEED, params())
    assert report.feasible
    assert report.games_needed == {"3.0–3.5": 21, "4.0+": 28}
    assert report.total_games == 49
    assert report.rounds_needed == {"3.0–3.5": 7, "4.0+": 7}
    assert report.games_per_team == {"3.0–3.5": 6, "4.0+": 7}
    assert report.total_capacity == 96
    assert report.max_concurrent_games == 7
    assert report.spare_capacity == 47
    assert report.rainout_covered
    assert sum(report.games_per_night) == 49
    assert report.fixes == []


def test_formula_matches_r_times_n_choose_2():
    for r in (1, 2, 3):
        report = check_feasibility({"D": 9}, params(matchups_per_pair=r, nights=12, slots_per_night=12))
        assert report.games_needed["D"] == r * 9 * 8 // 2


def test_too_few_courts_is_reported_with_working_fixes():
    p = params(court_ids=("C1",), slots_per_night=4)
    report = check_feasibility(SEED, p)
    assert not report.feasible
    assert "only 16 game spots" in report.problems[0]
    kinds = {f.kind: f for f in report.fixes}
    assert {"nights", "courts", "slots_per_night"} <= kinds.keys()
    # Every suggested fix really works.
    for fix in report.fixes:
        if fix.kind == "courts":
            fixed = replace(p, court_ids=tuple(range(fix.suggested)))
        else:
            fixed = replace(p, **{fix.kind: fix.suggested})
        assert check_feasibility(SEED, fixed).feasible, fix


def test_r_too_high_suggests_reducing_it():
    report = check_feasibility(SEED, params(matchups_per_pair=3))
    assert not report.feasible
    reduce = [f for f in report.fixes if f.kind == "matchups_per_pair"]
    assert reduce and reduce[0].suggested < 3


def test_per_team_limit_is_explained():
    report = check_feasibility({"D": 10}, params(nights=1, slots_per_night=4, court_ids=tuple(range(10))))
    assert not report.feasible
    assert any("must play 9 games" in p for p in report.problems)


def test_max_games_per_night_fix():
    report = check_feasibility(SEED, params(max_games_per_night=10))
    assert not report.feasible
    cap = [f for f in report.fixes if f.kind == "max_games_per_night"]
    assert cap and cap[0].suggested >= 13


def test_tiny_division_is_a_problem_not_a_crash():
    report = check_feasibility({"A": 1}, params())
    assert not report.feasible
    assert "at least 2 teams" in report.problems[0]


def test_rainout_warning_when_no_spare_room():
    # 4 teams, R=3 → 18 games in 9 rounds... tight: 2 courts × 3 slots × 3 nights = 18.
    report = check_feasibility({"D": 4}, params(nights=3, slots_per_night=3, court_ids=("C1", "C2"), matchups_per_pair=3))
    assert report.feasible
    assert report.spare_capacity == 0
    assert not report.rainout_covered


def test_twelve_teams_four_courts_five_weeks_is_feasible():
    # 66 games in 80 spots. Whole rounds alone need 6 nights; splitting rounds fits 5.
    report = check_feasibility({"3.5": 12}, params(nights=5, slots_per_night=4))
    assert report.feasible
    assert report.fixes == []


def test_one_night_short_suggests_exactly_one_more_night():
    report = check_feasibility({"3.5": 12}, params(nights=4, slots_per_night=4))
    assert not report.feasible
    nights = [f for f in report.fixes if f.kind == "nights"]
    assert nights and nights[0].suggested == 5
