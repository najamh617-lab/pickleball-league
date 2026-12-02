"""Pure pickleball score rules. No Django imports, so they're trivially testable.

A game is played to `points_to_win` (default 11) and must be won by
`win_by` (default 2). Ties are impossible. A game that goes past the target
ends the moment one side leads by `win_by`, so 12–10 and 13–11 are valid but
13–10 is not (it would have ended at 12–10) and 15–3 is not (it would have
ended at 11–3).
"""

from __future__ import annotations

ALLOWED_WIN_BY = (1, 2)


class InvalidScore(ValueError):
    """Raised when a submitted score can't be a finished pickleball game."""


def validate_game_score(
    score_a: int,
    score_b: int,
    *,
    points_to_win: int = 11,
    win_by: int = 2,
) -> int:
    """Validate a final score and return the winner: 0 for team A, 1 for team B."""
    if win_by not in ALLOWED_WIN_BY:
        raise ValueError(f"win_by must be one of {ALLOWED_WIN_BY}, got {win_by!r}.")
    if points_to_win < 1:
        raise ValueError("points_to_win must be at least 1.")

    for score in (score_a, score_b):
        if isinstance(score, bool) or not isinstance(score, int):
            raise InvalidScore("Scores must be whole numbers.")
        if score < 0:
            raise InvalidScore("Scores can't be negative.")

    if score_a == score_b:
        raise InvalidScore("Pickleball games can't end in a tie.")

    high, low = max(score_a, score_b), min(score_a, score_b)
    margin = high - low

    if high < points_to_win:
        raise InvalidScore(f"The winning team must reach at least {points_to_win} points.")
    if margin < win_by:
        raise InvalidScore(f"The winning team must win by at least {win_by}.")
    if high > points_to_win:
        if win_by == 1:
            raise InvalidScore(f"Games end at exactly {points_to_win} points.")
        if margin != win_by:
            raise InvalidScore(
                f"{high}–{low} isn't possible: a game past {points_to_win} ends as soon "
                f"as one team leads by {win_by}."
            )

    return 0 if score_a > score_b else 1
