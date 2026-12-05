"""End-to-end page tests through Django's test client: every page renders for the
right role, and permissions are enforced on the server."""

from datetime import date

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse

from leagues.models import League, Registration, Team
from scheduling.models import Game, Night, Schedule
from scoring.models import ScoreReport

PASSWORD = "pickleball-demo"


@pytest.fixture
def demo(db, settings, evening):
    settings.DEBUG = True
    call_command("seed_demo")  # published schedule; started a week ago; tonight is live
    return League.objects.get(slug="demo-league")


@pytest.fixture
def organizer_client(client, demo):
    client.login(username="demo_organizer", password=PASSWORD)
    return client


@pytest.fixture
def player_client(client, demo):
    client.login(username="demo_player01", password=PASSWORD)
    return client


def evening_now():
    from django.utils import timezone

    return timezone.now()  # frozen by the `evening` fixture


def test_future_game_cannot_be_scored_through_ui(client, demo):
    game = published_game(demo, status="scheduled", slot__starts_at__gt=evening_now())
    client.force_login(game.team_a.memberships.first().player.user)
    html = client.get(reverse("game_detail", args=[game.id])).content.decode()
    assert "Report the final score" not in html and "once the game starts" in html
    response = client.post(reverse("submit_score", args=[game.id]), {"score_a": 11, "score_b": 4}, follow=True)
    assert "started yet. You can report the score from" in response.content.decode()
    assert not ScoreReport.objects.filter(game=game).exists()


def published_game(league, **filters):
    return Game.objects.filter(schedule__league=league, schedule__status="published", **filters).first()


# --- Public / spectator ---------------------------------------------------


def test_public_pages_need_no_login(client, demo):
    team = Team.objects.filter(league=demo).first()
    game = published_game(demo)
    urls = [
        reverse("home"),
        reverse("league_detail", args=[demo.slug]),
        reverse("tonight", args=[demo.slug]),
        reverse("tonight_board", args=[demo.slug]),
        reverse("public_schedule", args=[demo.slug]),
        reverse("public_schedule", args=[demo.slug]) + f"?week=1&division={team.division_id}&team={team.id}",
        reverse("standings", args=[demo.slug]),
        reverse("team_detail", args=[demo.slug, team.id]),
        reverse("game_detail", args=[game.id]),
        reverse("join_team", args=[team.invite_token]),
        reverse("login"),
        reverse("signup"),
    ]
    for url in urls:
        response = client.get(url)
        assert response.status_code == 200, url


def test_live_board_polls_with_htmx_and_shows_scores(client, demo):
    response = client.get(reverse("tonight", args=[demo.slug]))
    html = response.content.decode()
    assert "Tonight" in html
    assert 'hx-get="/l/demo-league/tonight/board/"' in html
    assert "hx-trigger=\"every 20s\"" in html
    assert "Final" in html and "Pending" in html

    partial = client.get(reverse("tonight_board", args=[demo.slug])).content.decode()
    assert "<html" not in partial and 'id="board"' in partial


def test_standings_page_lists_both_divisions(client, demo):
    html = client.get(reverse("standings", args=[demo.slug])).content.decode()
    assert "3.0–3.5" in html and "4.0+" in html
    assert "Win %" in html


def test_draft_league_hidden_from_public(client, demo):
    demo.status = League.Status.DRAFT
    demo.save()
    assert client.get(reverse("league_detail", args=[demo.slug])).status_code == 403
    assert demo.slug not in client.get(reverse("home")).content.decode()


def test_unpublished_game_hidden_from_public(client, demo, organizer_client):
    draft = Schedule.objects.create(league=demo, version=99)
    from scheduling.models import TimeSlot

    published = demo.schedules.get(status="published")
    source = published.games.first()
    night = Night.objects.create(schedule=draft, date=date(2030, 1, 1), week_number=9)
    slot = TimeSlot.objects.create(night=night, index=0, starts_at=source.slot.starts_at)
    game = Game.objects.create(schedule=draft, division=source.division, slot=slot, court=source.court,
                               team_a=source.team_a, team_b=source.team_b, round_number=1)
    organizer_client.logout()
    assert client.get(reverse("game_detail", args=[game.id])).status_code == 403


# --- Organizer permissions ------------------------------------------------


def organizer_urls(league):
    team = Team.objects.filter(league=league).first()
    game = published_game(league)
    return [
        reverse("organizer_dashboard", args=[league.slug]),
        reverse("setup_basics", args=[league.slug]),
        reverse("setup_divisions", args=[league.slug]),
        reverse("setup_courts", args=[league.slug]),
        reverse("setup_format", args=[league.slug]),
        reverse("setup_review", args=[league.slug]),
        reverse("organizer_teams", args=[league.slug]),
        reverse("organizer_team_edit", args=[league.slug, team.id]),
        reverse("organizer_schedule", args=[league.slug]),
        reverse("organizer_game", args=[league.slug, game.id]),
        reverse("organizer_nights", args=[league.slug]),
    ]


def test_organizer_pages_render_for_organizer(organizer_client, demo):
    for url in organizer_urls(demo):
        assert organizer_client.get(url).status_code == 200, url
    assert organizer_client.get(reverse("organizer_home")).status_code == 200


def test_organizer_pages_redirect_anonymous_to_login(client, demo):
    for url in organizer_urls(demo):
        response = client.get(url)
        assert response.status_code == 302 and response.url.startswith(reverse("login")), url


def test_organizer_pages_forbidden_for_players(player_client, demo):
    for url in organizer_urls(demo):
        assert player_client.get(url).status_code == 403, url


def test_player_cannot_post_organizer_actions(player_client, demo):
    game = published_game(demo, status="scheduled")
    url = reverse("organizer_game", args=[demo.slug, game.id])
    assert player_client.post(url, {"action": "score", "score_a": 11, "score_b": 0}).status_code == 403
    game.refresh_from_db()
    assert game.status == "scheduled"
    assert player_client.post(reverse("apply_fix", args=[demo.slug]), {"kind": "courts", "value": 9}).status_code == 404
    assert player_client.post(reverse("league_status", args=[demo.slug]), {"action": "complete"}).status_code == 404


def test_co_organizer_has_access(client, demo):
    co = get_user_model().objects.create_user("co", password="pw-123456!")
    demo.co_organizers.add(co)
    client.login(username="co", password="pw-123456!")
    assert client.get(reverse("organizer_dashboard", args=[demo.slug])).status_code == 200


# --- Organizer flows ------------------------------------------------------


def test_league_creation_wizard_end_to_end(client, db):
    user = get_user_model().objects.create_user("org", password="pw-123456!")
    client.login(username="org", password="pw-123456!")
    response = client.post(reverse("league_create"), {
        "name": "Spring Ladder", "start_date": "2027-03-02", "num_weeks": 4,
        "play_weekdays": ["1"], "team_size": 2, "timezone": "America/Chicago",
    })
    league = League.objects.get(owner=user)
    assert response.url == reverse("setup_divisions", args=[league.slug])

    response = client.post(reverse("setup_divisions", args=[league.slug]), {
        "divisions-TOTAL_FORMS": 2, "divisions-INITIAL_FORMS": 0, "divisions-MIN_NUM_FORMS": 1, "divisions-MAX_NUM_FORMS": 1000,
        "divisions-0-name": "3.5", "divisions-0-expected_teams": 6, "divisions-0-max_teams": "",
        "divisions-1-name": "4.0", "divisions-1-expected_teams": 5, "divisions-1-max_teams": "",
    })
    assert response.status_code == 302, response.content
    assert league.divisions.count() == 2

    response = client.post(reverse("setup_courts", args=[league.slug]), {
        "court_count": 1, "start_time": "18:00", "end_time": "19:00", "slot_minutes": 30,
        "changeover_minutes": 0, "max_games_per_night": "",
    })
    assert response.status_code == 302
    assert league.courts.filter(is_active=True).count() == 1

    response = client.post(reverse("setup_format", args=[league.slug]), {
        "matchups_per_pair": 1, "points_to_win": 11, "win_by": 2, "forfeit_winner_score": 11,
        "forfeit_loser_score": 0, "rule_1": "win_pct", "rule_2": "head_to_head", "rule_3": "points_for", "rule_4": "",
    })
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.tiebreakers == ["win_pct", "head_to_head", "points_for"]

    # 25 games won't fit in 1 court × 2 slots × 4 nights: the review offers fixes.
    html = client.get(reverse("setup_review", args=[league.slug])).content.decode()
    assert "doesn&#x27;t fit yet" in html or "doesn't fit yet" in html
    assert "Use " in html and "courts" in html
    client.post(reverse("apply_fix", args=[league.slug]), {"kind": "courts", "value": 4})
    html = client.get(reverse("setup_review", args=[league.slug])).content.decode()
    assert "It fits." in html

    client.post(reverse("league_status", args=[league.slug]), {"action": "open"})
    league.refresh_from_db()
    assert league.status == League.Status.REGISTRATION


def test_divisions_formset_rejects_bad_input(organizer_client, demo):
    response = organizer_client.post(reverse("setup_divisions", args=[demo.slug]), {
        "divisions-TOTAL_FORMS": 1, "divisions-INITIAL_FORMS": 0, "divisions-MIN_NUM_FORMS": 1, "divisions-MAX_NUM_FORMS": 1000,
        "divisions-0-name": "", "divisions-0-expected_teams": 1,
    })
    assert response.status_code == 200  # re-rendered with errors


def test_courts_locked_after_publish(organizer_client, demo):
    before = demo.courts.filter(is_active=True).count()
    organizer_client.post(reverse("setup_courts", args=[demo.slug]), {
        "court_count": 9, "start_time": "18:00", "end_time": "23:00", "slot_minutes": 30, "changeover_minutes": 0,
    })
    assert demo.courts.filter(is_active=True).count() == before


def test_organizer_records_forfeit_and_cancels_through_ui(organizer_client, demo):
    game = published_game(demo, status="scheduled", score_reports__isnull=True)
    url = reverse("organizer_game", args=[demo.slug, game.id])
    organizer_client.post(url, {"action": "forfeit", "team": game.team_a_id})
    game.refresh_from_db()
    assert game.status == "forfeit" and game.winner_id == game.team_b_id
    organizer_client.post(url, {"action": "cancel"})
    game.refresh_from_db()
    assert game.status == "cancelled"


def test_organizer_score_validation_message(organizer_client, demo):
    game = published_game(demo, status="scheduled", score_reports__isnull=True)
    url = reverse("organizer_game", args=[demo.slug, game.id])
    response = organizer_client.post(url, {"action": "score", "score_a": 11, "score_b": 10}, follow=True)
    assert "win by at least 2" in response.content.decode()


def test_rainout_through_ui(organizer_client, demo):
    schedule = demo.schedules.get(status="published")
    night = schedule.nights.order_by("date")[2]  # a future night
    response = organizer_client.post(reverse("organizer_nights", args=[demo.slug]), {"night": night.id, "reason": "Rain"}, follow=True)
    night.refresh_from_db()
    assert night.status == Night.Status.CANCELLED
    assert "moved to make-up" in response.content.decode()


def test_generate_and_publish_through_ui(client, db, settings):
    settings.DEBUG = True
    call_command("seed_demo", start=date(2027, 1, 5), no_schedule=True)
    league = League.objects.get(slug="demo-league")
    client.login(username="demo_organizer", password=PASSWORD)
    url = reverse("organizer_schedule", args=[league.slug])
    client.post(url, {"action": "generate"})
    draft = league.schedules.get(status="draft")
    html = client.get(url).content.decode()
    assert f"Draft v{draft.version}" in html and "Publish" in html
    client.post(url, {"action": "publish", "schedule": draft.id})
    draft.refresh_from_db()
    assert draft.status == "published"
    # Players now see their games.
    client.logout()
    client.login(username="demo_player01", password=PASSWORD)
    html = client.get(reverse("my_schedule")).content.decode()
    assert html.count('class="game"') == 6  # 7-team division: 6 games each


# --- Player flows ---------------------------------------------------------


def test_signup_register_invite_and_join(client, db, settings):
    settings.DEBUG = True
    call_command("seed_demo", start=date(2027, 1, 5), no_schedule=True)
    league = League.objects.get(slug="demo-league")
    division = league.divisions.first()

    response = client.post(reverse("signup"), {
        "username": "newbie", "first_name": "New", "last_name": "Player", "email": "new@example.com",
        "password1": "a-Strong-pass-77", "password2": "a-Strong-pass-77",
    })
    assert response.status_code == 302
    response = client.post(reverse("league_register", args=[league.slug]), {
        "division": division.id, "mode": "new_team", "team_name": "Fresh Legs",
    })
    assert response.url == reverse("me")
    team = Team.objects.get(name="Fresh Legs")
    html = client.get(reverse("me")).content.decode()
    assert team.invite_token in html  # invite link shown while the team needs a partner

    client.logout()
    # Anonymous partner is sent to sign up, then joins.
    response = client.post(reverse("join_team", args=[team.invite_token]))
    assert response.url.startswith(reverse("signup"))
    client.post(reverse("signup"), {
        "username": "partner", "first_name": "Pat", "last_name": "Ner", "email": "pat@example.com",
        "password1": "a-Strong-pass-77", "password2": "a-Strong-pass-77",
    })
    client.post(reverse("join_team", args=[team.invite_token]))
    assert team.memberships.count() == 2


def test_score_submit_and_confirm_through_ui(client, demo):
    from scoring.services import reset_game

    game = published_game(demo, status="final")
    reset_game(game, demo.owner)  # every started demo game has a score; clear one
    a_user = game.team_a.memberships.first().player.user
    b_user = game.team_b.memberships.first().player.user

    client.force_login(a_user)
    html = client.get(reverse("game_detail", args=[game.id])).content.decode()
    assert "Report the final score" in html
    client.post(reverse("submit_score", args=[game.id]), {"score_a": 11, "score_b": 4})
    report = ScoreReport.objects.get(game=game, status="pending")

    client.force_login(b_user)
    html = client.get(reverse("me")).content.decode()
    assert "Confirm a score" in html
    client.post(reverse("confirm_score", args=[report.id]), {"next": reverse("me")})
    game.refresh_from_db()
    assert game.status == "final" and game.winner_id == game.team_a_id


def test_outsider_cannot_submit_score(client, demo):
    game = published_game(demo, status="scheduled", score_reports__isnull=True)
    outsider = get_user_model().objects.create_user("stranger", password="pw-123456!")
    client.force_login(outsider)
    html = client.get(reverse("game_detail", args=[game.id])).content.decode()
    assert "Report the final score" not in html
    response = client.post(reverse("submit_score", args=[game.id]), {"score_a": 11, "score_b": 0}, follow=True)
    assert "Only players in this game" in response.content.decode()
    assert not ScoreReport.objects.filter(game=game).exists()


def test_score_actions_require_login(client, demo):
    game = published_game(demo)
    response = client.post(reverse("submit_score", args=[game.id]), {"score_a": 11, "score_b": 0})
    assert response.status_code == 302 and reverse("login") in response.url


def test_withdraw_blocked_once_scheduled(player_client, demo):
    response = player_client.post(reverse("league_withdraw", args=[demo.slug]), follow=True)
    assert "already on the schedule" in response.content.decode()
    assert Registration.objects.filter(player__user__username="demo_player01").exclude(status="withdrawn").exists()


def test_times_render_in_league_time_zone(client, demo, player_client):
    # Demo games run 6:00–9:00 pm America/Chicago (midnight UTC onward).
    board = client.get(reverse("tonight", args=[demo.slug])).content.decode()
    assert "6:00 PM" in board and "12:00 AM" not in board
    me = player_client.get(reverse("my_schedule")).content.decode()
    assert " PM" in me and "12:00 AM" not in me and "12:30 AM" not in me


def test_time_zone_locked_after_publish(organizer_client, demo):
    organizer_client.post(reverse("setup_basics", args=[demo.slug]), {
        "name": demo.name, "start_date": demo.start_date.isoformat(), "num_weeks": demo.num_weeks,
        "play_weekdays": demo.play_weekdays, "team_size": demo.team_size, "timezone": "America/New_York",
    })
    demo.refresh_from_db()
    assert demo.timezone == "America/Chicago"


def test_fix_redirect_stays_on_site(client, db, settings):
    settings.DEBUG = True
    call_command("seed_demo", start=date(2027, 1, 5), no_schedule=True)
    league = League.objects.get(slug="demo-league")
    client.login(username="demo_organizer", password=PASSWORD)
    url = reverse("apply_fix", args=[league.slug])

    response = client.post(url, {"kind": "courts", "value": 5, "next": "https://evil.example/phish"})
    assert response.url == reverse("setup_review", args=[league.slug])

    response = client.post(url, {"kind": "courts", "value": 5, "next": "/organize/"})
    assert response.url == "/organize/"


def test_stale_draft_warning_and_disabled_publish(client, db, settings):
    from scheduling import services as scheduling_services

    settings.DEBUG = True
    call_command("seed_demo", start=date(2027, 1, 5), no_schedule=True)
    league = League.objects.get(slug="demo-league")
    draft = scheduling_services.generate_schedule(league, seed=1)
    scheduling_services.set_court_count(league, 3)
    client.login(username="demo_organizer", password=PASSWORD)

    page = client.get(reverse("organizer_schedule", args=[league.slug])).content.decode()
    assert "built before the courts changed" in page
    assert 'type="submit" disabled>Publish' in page

    response = client.post(
        reverse("organizer_schedule", args=[league.slug]), {"action": "publish", "schedule": draft.pk}, follow=True
    )
    assert "Regenerate it, then publish" in response.content.decode()
    draft.refresh_from_db()
    assert draft.status == Schedule.Status.DRAFT


def test_live_board_labels_each_unscored_game_by_time(client, demo, evening):
    """At 7:15 pm: the 7:00 games are playing, later ones are up next, and an
    unscored 6:00 game is waiting for its score, not "up next"."""
    from scoring.services import reset_game

    tonight = Night.objects.get(schedule__league=demo, schedule__status="published", date=evening.date())
    early = Game.objects.filter(slot__night=tonight, slot__index=0).first()
    reset_game(early, demo.owner)
    Game.objects.filter(slot__night=tonight, slot__index=2).update(status="scheduled")
    ScoreReport.objects.filter(game__slot__night=tonight, game__slot__index=2).delete()

    board = client.get(reverse("tonight_board", args=[demo.slug]))
    games = {g.pk: g for row in board.context["grid"].rows for g in row.cells if g}
    assert games[early.pk].phase == "awaiting"
    assert {g.phase for g in games.values() if g.slot.index == 2} == {"playing"}
    assert {g.phase for g in games.values() if g.slot.index > 2} == {"upcoming"}
    html = board.content.decode()
    assert "Awaiting score" in html and "Playing" in html and "Up next" in html
    assert "no-cache" in board.headers.get("Cache-Control", "")
