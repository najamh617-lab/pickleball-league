"""Tiebreaker identifiers shared by league settings and the standings engine.

Standings sort by each key in the league's ordered list. The ranking
algorithm itself (including multi-team head-to-head) is in
`scoring/standings.py`; this module only defines the vocabulary and
validates a league's configuration.
"""

from __future__ import annotations

WIN_PCT = "win_pct"
POINTS_FOR = "points_for"
POINT_DIFF = "point_diff"
HEAD_TO_HEAD = "head_to_head"

TIEBREAKER_LABELS: dict[str, str] = {
    WIN_PCT: "Win %",
    POINTS_FOR: "Total points scored",
    POINT_DIFF: "Point differential",
    HEAD_TO_HEAD: "Head-to-head record",
}

SHORT_LABELS: dict[str, str] = {
    WIN_PCT: "win %",
    POINTS_FOR: "points",
    POINT_DIFF: "+/−",
    HEAD_TO_HEAD: "head-to-head",
}

DEFAULT_TIEBREAKERS: tuple[str, ...] = (WIN_PCT, POINTS_FOR)


def default_tiebreakers() -> list[str]:
    """Callable default for the JSONField (a fresh list each time)."""
    return list(DEFAULT_TIEBREAKERS)


def validate_tiebreakers(value) -> list[str]:
    """Return the list unchanged if valid, otherwise raise ValueError."""
    if not isinstance(value, list) or not value:
        raise ValueError("Choose at least one ranking rule.")
    unknown = [key for key in value if key not in TIEBREAKER_LABELS]
    if unknown:
        raise ValueError(f"Unknown ranking rule(s): {', '.join(map(str, unknown))}.")
    if len(set(value)) != len(value):
        raise ValueError("Each ranking rule can only appear once.")
    return value
