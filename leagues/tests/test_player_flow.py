"""What players see and can do on their own pages."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from leagues import services
from leagues.models import League
from scheduling.models import Night, Schedule, TimeSlot
from scoring import services as scoring


@pytest.fixture
def open_league(league):
    league.status = League.Status.REGISTRATION
    league.save()
    return league


@pytest.fixture
def player(client, make_user):
    user = make_user()
    client.force_login(user)
    return user.player


def page(client, name, *args):
    return client.get(reverse(name, args=args)).content.decode()


# --- Registration ---------------------------------------------------------


def test_waitlisted_player_sees_their_place(client, open_league, division, player, make_user):
    division.max_teams = 1
    division.save()
    services.register_with_new_team(make_user().player, division, "One")
    services.register_with_new_team(player, division, "Two")

    html = page(client, "me")
    assert "not in a league yet" not in html
    assert "waitlist" in html


def test_player_taken_off_a_team_still_sees_their_registration(client, open_league, division, player, make_user):
    partner = make_user().player
    team = services.organizer_save_team(division, "Duo", [player, partner])
    services.organizer_save_team(division, "Duo", [partner], team=team)

    html = page(client, "me")
    assert "not in a league yet" not in html
    assert open_league.name in html


def test_solo_player_can_withdraw_from_my_games(client, open_league, division, player):
    services.register_solo(player, division)
    assert reverse("league_withdraw", args=[open_league.slug]) in page(client, "me")


def test_register_page_hides_the_form_once_the_league_is_running(client, open_league, division, player):
    open_league.status = League.Status.ACTIVE  # published without closing registration
    open_league.save()
    html = page(client, "league_register", open_league.slug)
    assert "Registration is closed" in html


# --- Games and scores -----------------------------------------------------


@pytest.fixture
def season(schedule, open_league, division, player, make_user, make_team, make_game):
    """Four games last week without scores, and one next week."""
    schedule.status = Schedule.Status.PUBLISHED
    schedule.save()
    mine = services.organizer_save_team(division, "Mine", [player, make_user().player])
    now = timezone.now()
    games = []
    for week, (days, count) in enumerate([(-7, 4), (7, 1)], start=1):
        start = now + timedelta(days=days)
        night = Night.objects.create(schedule=schedule, date=start.date(), week_number=week)
        for i in range(count):
            slot = TimeSlot.objects.create(night=night, index=i, starts_at=start + timedelta(minutes=30 * i))
            games.append(make_game(mine, make_team(division, name=f"Rival {week}-{i}"), game_slot=slot))
    return games


def test_next_games_are_upcoming_and_past_games_ask_for_a_score(client, season):
    entry = client.get(reverse("me")).context["entries"][0]
    assert entry["upcoming"] == [season[-1]]
    assert entry["needs_score"] == season[:4]


def test_game_with_a_reported_score_no_longer_asks_for_one(client, season, player):
    scoring.submit_score(season[0], player.user, 11, 4)
    entry = client.get(reverse("me")).context["entries"][0]
    assert entry["needs_score"] == season[1:4]


def test_player_can_correct_their_own_pending_score(client, season, player):
    game = season[0]
    scoring.submit_score(game, player.user, 11, 4)
    html = page(client, "game_detail", game.pk)
    assert "Correct the score" in html
    assert "Pending" in html

    client.post(reverse("submit_score", args=[game.pk]), {"score_a": 11, "score_b": 7})
    assert scoring.pending_report(game).score_b == 7


def test_rejected_score_explains_itself(client, season):
    response = client.post(
        reverse("submit_score", args=[season[0].pk]), {"score_a": 11, "score_b": 11}, follow=True
    )
    assert "tie" in response.content.decode()


def test_organizer_dashboard_lists_unconfirmed_scores(client, season, player, organizer, league):
    scoring.submit_score(season[0], player.user, 11, 4)
    client.force_login(organizer)
    assert "Waiting for confirmation" in page(client, "organizer_dashboard", league.slug)
