from datetime import date

import pytest
from django.core.management import CommandError, call_command

from leagues.models import League, Registration, Team, TeamMembership


@pytest.fixture(autouse=True)
def debug_on(settings):
    settings.DEBUG = True


def _seed(**kwargs):
    kwargs.setdefault("start", date(2027, 1, 5))
    kwargs.setdefault("no_schedule", True)
    call_command("seed_demo", **kwargs)


@pytest.mark.django_db
def test_seed_creates_expected_league():
    _seed()
    league = League.objects.get(slug="demo-league")

    assert league.courts.count() == 4
    assert league.num_weeks == 4 and len(league.play_dates()) == 4
    assert league.slots_per_night == 6
    assert [(d.name, d.teams.count()) for d in league.divisions.all()] == [("3.0–3.5", 7), ("4.0+", 8)]
    assert all(t.memberships.count() == 2 for t in Team.objects.filter(league=league))
    assert Registration.objects.filter(league=league, status="approved").count() == 30
    assert TeamMembership.objects.filter(league=league).count() == 30
    league.full_clean()


@pytest.mark.django_db
def test_seed_refuses_to_duplicate_and_reset_recreates():
    _seed()
    with pytest.raises(CommandError, match="already exists"):
        _seed()
    _seed(reset=True)
    assert League.objects.filter(slug="demo-league").count() == 1


@pytest.mark.django_db
def test_seed_refuses_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        _seed()


@pytest.mark.django_db
def test_default_seed_publishes_and_scores_a_schedule(evening):
    from scheduling.models import Game, Schedule
    from scoring.models import ScoreReport

    call_command("seed_demo")
    league = League.objects.get(slug="demo-league")
    schedule = league.schedules.get(status=Schedule.Status.PUBLISHED)
    assert schedule.games.count() == 49
    assert schedule.games.filter(status=Game.Status.FINAL).count() > 0
    assert ScoreReport.objects.filter(game__schedule=schedule, status="pending").exists()
    # Nothing that hasn't started yet has a score.
    assert not ScoreReport.objects.filter(game__schedule=schedule, game__slot__starts_at__gt=evening).exists()
