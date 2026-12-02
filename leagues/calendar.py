"""Pure date/time helpers for league time frames (no Django imports)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta


def play_dates(start_date: date, num_weeks: int, weekdays: list[int]) -> list[date]:
    """Every date in the league window that falls on a play weekday.

    The window is `num_weeks * 7` days starting at `start_date` (inclusive).
    Weekdays follow Python's convention: 0 = Monday … 6 = Sunday.
    """
    wanted = set(weekdays)
    days = (start_date + timedelta(days=offset) for offset in range(num_weeks * 7))
    return [day for day in days if day.weekday() in wanted]


def week_number(start_date: date, day: date) -> int:
    """1-based league week that `day` falls in."""
    return (day - start_date).days // 7 + 1


def slots_per_night(
    start: time,
    end: time,
    slot_minutes: int,
    changeover_minutes: int = 0,
) -> int:
    """How many games fit back-to-back on one court between `start` and `end`.

    The changeover gap is only needed *between* games, so the last game may
    finish exactly at `end`.
    """
    if slot_minutes <= 0:
        return 0
    anchor = date(2000, 1, 1)
    window = (datetime.combine(anchor, end) - datetime.combine(anchor, start)).total_seconds() // 60
    if window < slot_minutes:
        return 0
    step = slot_minutes + changeover_minutes
    return 1 + int(window - slot_minutes) // step


def slot_start_times(
    start: time,
    count: int,
    slot_minutes: int,
    changeover_minutes: int = 0,
) -> list[time]:
    """Start time of each slot in a night."""
    anchor = datetime.combine(date(2000, 1, 1), start)
    step = timedelta(minutes=slot_minutes + changeover_minutes)
    return [(anchor + step * i).time() for i in range(count)]
