from datetime import time

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from leagues.models import Division, Registration, Team, TeamMembership


def test_league_defaults(league):
    assert league.team_size == 2
    assert league.points_to_win == 11 and league.win_by == 2
    assert league.tiebreakers == ["win_pct", "points_for"]
    assert league.slots_per_night == 6
    assert len(league.play_dates()) == 4
    league.full_clean()  # the fixture itself is valid


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("play_weekdays", []),
        ("play_weekdays", [7]),
        ("play_weekdays", [1, 1]),
        ("play_weekdays", "tue"),
        ("end_time", time(17, 0)),
        ("end_time", time(18, 15)),  # window shorter than one game
        ("timezone", "Mars/Olympus"),
        ("tiebreakers", ["coin_flip"]),
        ("forfeit_winner_score", 0),
    ],
)
def test_league_validation_rejects_bad_settings(league, field, value):
    setattr(league, field, value)
    with pytest.raises(ValidationError) as exc:
        league.full_clean()
    assert field in exc.value.message_dict


def test_is_organizer_is_per_league(league, organizer, make_user):
    co_organizer, stranger = make_user(), make_user()
    league.co_organizers.add(co_organizer)

    assert league.is_organizer(organizer)
    assert league.is_organizer(co_organizer)
    assert not league.is_organizer(stranger)


def test_is_organizer_false_for_anonymous(league):
    from django.contrib.auth.models import AnonymousUser

    assert not league.is_organizer(AnonymousUser())


def test_one_active_registration_per_player_per_league(league, division, make_user):
    other_division = Division.objects.create(league=league, name="4.0")
    player = make_user().player
    first = Registration.objects.create(division=division, player=player)
    assert first.league_id == league.id  # denormalized automatically

    with pytest.raises(IntegrityError), transaction.atomic():
        Registration.objects.create(division=other_division, player=player)

    # Withdrawing frees the player to register elsewhere.
    first.status = Registration.Status.WITHDRAWN
    first.save()
    Registration.objects.create(division=other_division, player=player)


def test_registration_full_clean_reports_duplicate(division, make_user):
    player = make_user().player
    Registration.objects.create(division=division, player=player)
    with pytest.raises(ValidationError):
        Registration(division=division, player=player).full_clean()


def test_team_size_limit_comes_from_league(league, division, make_team, make_user):
    team = make_team(division, players=2)
    extra = TeamMembership(team=team, player=make_user().player)
    with pytest.raises(ValidationError, match="already has 2 players"):
        extra.full_clean()

    league.team_size = 1  # singles: no schema change needed
    league.save()
    solo = make_team(division, players=0)
    TeamMembership.objects.create(team=solo, player=make_user().player)
    solo.refresh_from_db()
    assert solo.is_full


def test_player_can_only_be_on_one_team_per_league(league, division, make_team, make_user):
    other_division = Division.objects.create(league=league, name="4.0")
    player = make_user().player
    TeamMembership.objects.create(team=make_team(division, players=0), player=player)

    with pytest.raises(IntegrityError), transaction.atomic():
        TeamMembership.objects.create(team=make_team(other_division, players=0), player=player)


def test_team_names_unique_per_division_and_tokens_unique(division, make_team):
    team = make_team(division, name="Dinkers")
    assert team.invite_token
    with pytest.raises(IntegrityError), transaction.atomic():
        Team.objects.create(division=division, name="Dinkers")


def test_deleting_league_cascades_even_with_games(league, division, make_team, make_game):
    make_game(make_team(division), make_team(division))
    league.delete()  # RESTRICT on Game FKs must not block a full league delete
