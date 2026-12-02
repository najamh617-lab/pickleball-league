"""The admin must enforce the same league rules as the app's own pages.

Each test here reproduces a bug found by posting to the admin: the hidden,
derived `league` field made Django skip the one-per-league constraints, and
inline rows were validated one at a time.
"""

import pytest
from django.core.exceptions import ValidationError

from leagues.models import Division, League, Registration, Team, TeamMembership
from scheduling.models import Schedule

MGMT = {
    "memberships-INITIAL_FORMS": 0,
    "memberships-MIN_NUM_FORMS": 0,
    "memberships-MAX_NUM_FORMS": 1000,
}


@pytest.fixture
def admin_client_(client, make_user):
    client.force_login(make_user(is_staff=True, is_superuser=True))
    return client


def _team_post(division, name, players, team=None):
    """Form data for the team admin page. Existing members are kept."""
    existing = list(team.memberships.all()) if team else []
    data = {
        "division": division.pk,
        "name": name,
        "captain": "",
        **MGMT,
        "memberships-INITIAL_FORMS": len(existing),
        "memberships-TOTAL_FORMS": len(existing) + len(players),
    }
    for i, m in enumerate(existing):
        data.update({f"memberships-{i}-id": m.pk, f"memberships-{i}-player": m.player_id})
        if team:
            data[f"memberships-{i}-team"] = team.pk
    for j, player in enumerate(players, start=len(existing)):
        data[f"memberships-{j}-player"] = player.pk
        if team:
            data[f"memberships-{j}-team"] = team.pk
    return data


def test_duplicate_registration_is_a_form_error_not_a_crash(admin_client_, league, division, make_user):
    other = Division.objects.create(league=league, name="4.0")
    player = make_user().player
    Registration.objects.create(division=division, player=player)

    response = admin_client_.post(
        "/admin/leagues/registration/add/",
        {"division": other.pk, "player": player.pk, "status": "pending", "note": ""},
    )

    assert response.status_code == 200
    assert "already registered in this league" in response.content.decode()
    assert Registration.objects.filter(player=player).count() == 1


def test_player_on_another_team_is_rejected(admin_client_, division, make_team):
    taken = make_team(division).memberships.first().player
    empty = Team.objects.create(division=division, name="Empty")

    response = admin_client_.post(
        f"/admin/leagues/team/{empty.pk}/change/", _team_post(division, "Empty", [taken], team=empty)
    )

    assert response.status_code == 200
    assert "already on a team in this league" in response.content.decode()
    assert not empty.memberships.exists()


def test_player_on_another_team_is_rejected_when_adding_a_new_team(admin_client_, division, make_team):
    taken = make_team(division).memberships.first().player

    response = admin_client_.post("/admin/leagues/team/add/", _team_post(division, "Brand New", [taken]))

    assert response.status_code == 200
    assert "already on a team in this league" in response.content.decode()
    assert not Team.objects.filter(name="Brand New").exists()


def test_new_team_cannot_exceed_team_size(admin_client_, division, make_user):
    players = [make_user().player for _ in range(3)]

    response = admin_client_.post("/admin/leagues/team/add/", _team_post(division, "Trio", players))

    assert response.status_code == 200
    assert "at most 2 player(s)" in response.content.decode()
    assert not Team.objects.filter(name="Trio").exists()


def test_same_player_twice_on_one_team_is_rejected(admin_client_, division, make_user):
    player = make_user().player

    response = admin_client_.post("/admin/leagues/team/add/", _team_post(division, "Echo", [player, player]))

    assert response.status_code == 200
    assert "only be listed once" in response.content.decode()


def test_valid_new_team_saves_with_league_filled_in(admin_client_, league, division, make_user):
    players = [make_user().player for _ in range(2)]

    response = admin_client_.post("/admin/leagues/team/add/", _team_post(division, "Duo", players))

    assert response.status_code == 302
    team = Team.objects.get(name="Duo")
    assert team.league_id == league.id
    assert {m.league_id for m in team.memberships.all()} == {league.id}


def test_team_cannot_move_to_another_league(league, division, make_team, organizer):
    team = make_team(division)
    other_league = League.objects.create(
        owner=organizer,
        name="Other",
        slug="other",
        start_date=league.start_date,
        num_weeks=1,
        play_weekdays=[1],
        start_time=league.start_time,
        end_time=league.end_time,
    )
    team.division = Division.objects.create(league=other_league, name="3.5")

    with pytest.raises(ValidationError) as exc:
        team.full_clean()
    assert "different league" in str(exc.value)


def test_scheduled_team_cannot_change_division(league, division, make_team, make_game, schedule):
    team_a, team_b = make_team(division), make_team(division)
    make_game(team_a, team_b)
    schedule.status = Schedule.Status.PUBLISHED
    schedule.save()

    team_a.division = Division.objects.create(league=league, name="4.0")
    with pytest.raises(ValidationError) as exc:
        team_a.full_clean()
    assert "published schedule" in str(exc.value)


def test_unscheduled_team_can_change_division(league, division, make_team):
    team = make_team(division)
    team.division = Division.objects.create(league=league, name="4.0")
    team.full_clean()  # no error: nothing is scheduled yet


def test_game_results_are_read_only_in_admin(admin_client_, division, make_team, make_game):
    game = make_game(make_team(division), make_team(division))

    page = admin_client_.get(f"/admin/scheduling/game/{game.pk}/change/").content.decode()

    assert 'name="score_a"' not in page
    assert 'name="winner"' not in page
    assert 'name="court"' in page  # scheduling fields stay editable


def test_score_reports_are_view_only_in_admin(admin_client_):
    assert admin_client_.get("/admin/scoring/scorereport/add/").status_code == 403


@pytest.mark.parametrize(
    "url",
    [
        "/admin/leagues/league/",
        "/admin/leagues/league/add/",
        "/admin/leagues/team/",
        "/admin/leagues/registration/",
        "/admin/scheduling/schedule/",
        "/admin/scheduling/game/",
        "/admin/scheduling/night/",
        "/admin/scoring/scorereport/",
        "/admin/accounts/player/",
    ],
)
def test_admin_pages_render(admin_client_, league, url):
    assert admin_client_.get(url).status_code == 200


def test_membership_model_check_still_applies_outside_admin(division, make_team, make_user):
    team = make_team(division)
    extra = TeamMembership(team=team, player=make_user().player)
    with pytest.raises(ValidationError):
        extra.full_clean()
