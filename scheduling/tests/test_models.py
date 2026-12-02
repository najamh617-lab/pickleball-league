from datetime import datetime, timezone

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import RestrictedError

from leagues.models import Court, Division
from scheduling.models import Game, Schedule, TimeSlot


@pytest.fixture
def teams(division, make_team):
    return [make_team(division, name=f"T{i}") for i in range(4)]


def test_game_cannot_be_against_itself(make_game, teams):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_game(teams[0], teams[0])


def test_one_game_per_court_per_slot(make_game, teams):
    make_game(teams[0], teams[1])
    with pytest.raises(IntegrityError), transaction.atomic():
        make_game(teams[2], teams[3])  # same default court and slot


def test_final_game_requires_a_result(make_game, teams):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_game(teams[0], teams[1], status=Game.Status.FINAL)


def test_scheduled_game_cannot_carry_a_score(make_game, teams):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_game(teams[0], teams[1], score_a=11, score_b=3)


def test_winner_must_have_higher_score(make_game, teams):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_game(
            teams[0], teams[1],
            status=Game.Status.FINAL, score_a=11, score_b=5,
            winner=teams[1], result_source=Game.ResultSource.CONFIRMED,
        )


def test_valid_final_game(make_game, teams):
    game = make_game(
        teams[0], teams[1],
        status=Game.Status.FINAL, score_a=12, score_b=10,
        winner=teams[0], result_source=Game.ResultSource.CONFIRMED,
    )
    game.full_clean()
    assert game.counts_in_standings


def test_clean_applies_pickleball_score_rules(make_game, teams):
    game = make_game(
        teams[0], teams[1],
        status=Game.Status.FINAL, score_a=13, score_b=10,  # DB allows it; rules don't
        winner=teams[0], result_source=Game.ResultSource.OVERRIDE,
    )
    with pytest.raises(ValidationError, match="isn't possible"):
        game.full_clean()


def test_clean_rejects_team_twice_in_same_slot(league, make_game, teams):
    court_2 = league.courts.get(name="Court 2")
    make_game(teams[0], teams[1])
    clash = Game(
        schedule=Schedule.objects.get(), division=teams[0].division,
        slot=TimeSlot.objects.get(), court=court_2,
        team_a=teams[0], team_b=teams[2], round_number=2,
    )
    with pytest.raises(ValidationError, match="already has a game"):
        clash.full_clean()


def test_clean_rejects_cross_league_and_cross_division(league, organizer, make_game, teams, make_team):
    other_division = Division.objects.create(league=league, name="4.0")
    outsider = make_team(other_division)
    game = Game(
        schedule=Schedule.objects.get(), division=teams[0].division,
        slot=TimeSlot.objects.get(), court=league.courts.first(),
        team_a=teams[0], team_b=outsider, round_number=1,
    )
    with pytest.raises(ValidationError, match="Team B isn't in this division"):
        game.full_clean()

    from leagues.models import League

    other_league = League.objects.create(
        owner=organizer, name="Other", slug="other", start_date=league.start_date,
        num_weeks=1, play_weekdays=[1], start_time=league.start_time, end_time=league.end_time,
    )
    game.team_b = teams[1]
    game.court = Court.objects.create(league=other_league, name="Court X")
    with pytest.raises(ValidationError, match="Court belongs to a different league"):
        game.full_clean()


def test_makeup_flag(make_game, teams, slot):
    game = make_game(teams[0], teams[1])
    assert not game.is_makeup
    later = TimeSlot.objects.create(
        night=slot.night, index=1, starts_at=datetime(2027, 1, 6, 0, 30, tzinfo=timezone.utc)
    )
    game.original_slot, game.slot = game.slot, later
    game.save()
    assert game.is_makeup


def test_only_one_published_schedule_per_league(league, schedule):
    schedule.status = Schedule.Status.PUBLISHED
    schedule.save()
    Schedule.objects.create(league=league, version=2)  # drafts are fine
    with pytest.raises(IntegrityError), transaction.atomic():
        Schedule.objects.create(league=league, version=3, status=Schedule.Status.PUBLISHED)


def test_team_with_games_cannot_be_deleted_directly(make_game, teams):
    make_game(teams[0], teams[1])
    with pytest.raises(RestrictedError):
        teams[0].delete()
