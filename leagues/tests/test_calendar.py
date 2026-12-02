from datetime import date, time

from leagues.calendar import play_dates, slot_start_times, slots_per_night, week_number


def test_play_dates_single_night_four_weeks():
    dates = play_dates(date(2027, 1, 5), 4, [1])  # Tuesdays
    assert dates == [date(2027, 1, 5), date(2027, 1, 12), date(2027, 1, 19), date(2027, 1, 26)]


def test_play_dates_two_nights_per_week_starting_mid_week():
    # Start on a Wednesday; Tue + Thu nights over 2 weeks (Wed Jan 6 – Tue Jan 19).
    dates = play_dates(date(2027, 1, 6), 2, [1, 3])
    assert dates == [date(2027, 1, 7), date(2027, 1, 12), date(2027, 1, 14), date(2027, 1, 19)]


def test_week_number():
    start = date(2027, 1, 5)
    assert week_number(start, start) == 1
    assert week_number(start, date(2027, 1, 11)) == 1
    assert week_number(start, date(2027, 1, 12)) == 2


def test_slots_per_night_without_changeover():
    assert slots_per_night(time(18, 0), time(21, 0), 30) == 6


def test_changeover_is_only_needed_between_games():
    # 180 min, 30-min games, 5-min gaps: starts at 0,35,70,105,140 (last ends at 170).
    assert slots_per_night(time(18, 0), time(21, 0), 30, 5) == 5
    # Exactly two games with a 10-minute gap fit in 70 minutes.
    assert slots_per_night(time(18, 0), time(19, 10), 30, 10) == 2


def test_window_shorter_than_one_game():
    assert slots_per_night(time(18, 0), time(18, 20), 30) == 0
    assert slots_per_night(time(21, 0), time(18, 0), 30) == 0


def test_slot_start_times():
    assert slot_start_times(time(18, 0), 3, 30, 5) == [time(18, 0), time(18, 35), time(19, 10)]
