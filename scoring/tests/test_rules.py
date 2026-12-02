import pytest

from scoring.rules import InvalidScore, validate_game_score
from scoring.tiebreakers import DEFAULT_TIEBREAKERS, validate_tiebreakers


@pytest.mark.parametrize(
    ("a", "b", "winner"),
    [
        (11, 0, 0),
        (11, 9, 0),
        (9, 11, 1),
        (12, 10, 0),
        (13, 11, 0),
        (20, 22, 1),  # long deuce game
    ],
)
def test_valid_scores_return_winner(a, b, winner):
    assert validate_game_score(a, b) == winner


@pytest.mark.parametrize(
    ("a", "b", "message"),
    [
        (11, 11, "tie"),
        (10, 8, "at least 11"),
        (11, 10, "win by at least 2"),
        (13, 10, "isn't possible"),  # would have ended 12-10
        (15, 3, "isn't possible"),  # would have ended 11-3
        (-1, 11, "negative"),
        (11.0, 5, "whole numbers"),
        (True, 11, "whole numbers"),
    ],
)
def test_invalid_scores_are_rejected(a, b, message):
    with pytest.raises(InvalidScore, match=message):
        validate_game_score(a, b)


def test_custom_target_of_15():
    assert validate_game_score(15, 13, points_to_win=15) == 0
    with pytest.raises(InvalidScore):
        validate_game_score(11, 5, points_to_win=15)


def test_win_by_one_means_games_end_exactly_at_target():
    assert validate_game_score(11, 10, win_by=1) == 0
    with pytest.raises(InvalidScore, match="exactly 11"):
        validate_game_score(12, 11, win_by=1)


def test_unsupported_win_by_is_a_programming_error():
    with pytest.raises(ValueError):
        validate_game_score(11, 0, win_by=3)


def test_default_tiebreakers_match_client_rule():
    assert list(DEFAULT_TIEBREAKERS) == ["win_pct", "points_for"]
    assert validate_tiebreakers(["win_pct", "head_to_head", "point_diff", "points_for"])


@pytest.mark.parametrize("value", [[], "win_pct", ["win_pct", "win_pct"], ["coin_flip"]])
def test_invalid_tiebreakers(value):
    with pytest.raises(ValueError):
        validate_tiebreakers(value)
