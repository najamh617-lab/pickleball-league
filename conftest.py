"""Shared pytest fixtures. Plain helpers instead of factory_boy keeps deps small."""

from datetime import date, datetime, time, timezone
from itertools import count

import pytest
from django.contrib.auth import get_user_model

from leagues.models import Court, Division, League, Team, TeamMembership
from scheduling.models import Game, Night, Schedule, TimeSlot

_ids = count(1)


@pytest.fixture(autouse=True)
def _fast_password_hashing(settings):
    """The real hasher is deliberately slow (~0.2s per user); tests that load
    the 31-user demo league would spend most of their time hashing."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def evening(monkeypatch):
    """Freeze the clock at 7:15 pm today in the demo league's time zone.

    The demo data scores only games that have started, so tests that check
    tonight's live scores need a fixed time of day.
    """
    from datetime import UTC, datetime, time
    from zoneinfo import ZoneInfo

    from django.utils import timezone as dj_tz

    chicago = ZoneInfo("America/Chicago")
    real_now = dj_tz.now
    frozen = datetime.combine(real_now().astimezone(chicago).date(), time(19, 15), tzinfo=chicago)
    monkeypatch.setattr(dj_tz, "now", lambda: frozen.astimezone(UTC))
    return frozen


@pytest.fixture
def make_user(db):
    def _make(**kwargs):
        n = next(_ids)
        kwargs.setdefault("username", f"user{n}")
        kwargs.setdefault("password", "test-pass-123")
        return get_user_model().objects.create_user(**kwargs)

    return _make


@pytest.fixture
def organizer(make_user):
    return make_user(username="organizer")


@pytest.fixture
def league(organizer):
    lg = League.objects.create(
        owner=organizer,
        name="Test League",
        slug="test-league",
        start_date=date(2027, 1, 5),  # a Tuesday
        num_weeks=4,
        play_weekdays=[1],
        start_time=time(18, 0),
        end_time=time(21, 0),
        slot_minutes=30,
    )
    for i in range(1, 5):
        Court.objects.create(league=lg, name=f"Court {i}", order=i)
    return lg


@pytest.fixture
def division(league):
    return Division.objects.create(league=league, name="3.5", expected_teams=4)


@pytest.fixture
def make_team(make_user):
    def _make(division, name=None, players=2):
        team = Team.objects.create(division=division, name=name or f"Team {next(_ids)}")
        for _ in range(players):
            TeamMembership.objects.create(team=team, player=make_user().player)
        return team

    return _make


@pytest.fixture
def schedule(league):
    return Schedule.objects.create(league=league, version=1)


@pytest.fixture
def slot(schedule):
    night = Night.objects.create(schedule=schedule, date=date(2027, 1, 5), week_number=1)
    return TimeSlot.objects.create(
        night=night, index=0, starts_at=datetime(2027, 1, 6, 0, 0, tzinfo=timezone.utc)
    )


@pytest.fixture
def make_game(schedule, slot, division):
    def _make(team_a, team_b, court=None, game_slot=None, **kwargs):
        return Game.objects.create(
            schedule=schedule,
            division=division,
            slot=game_slot or slot,
            court=court or schedule.league.courts.first(),
            team_a=team_a,
            team_b=team_b,
            round_number=1,
            **kwargs,
        )

    return _make
