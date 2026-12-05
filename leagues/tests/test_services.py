"""Registration and team formation rules."""

import pytest

from leagues import services
from leagues.models import Division, League, Registration, TeamMembership


@pytest.fixture
def open_league(league):
    league.status = League.Status.REGISTRATION
    league.save()
    return league


@pytest.fixture
def player(make_user):
    return make_user().player


def test_register_with_new_team_makes_captain(open_league, division, player):
    team = services.register_with_new_team(player, division, "Dinkers")
    assert team.captain == player
    assert list(team.memberships.values_list("player", flat=True)) == [player.id]
    assert Registration.objects.get(player=player).status == Registration.Status.APPROVED


def test_partner_joins_with_invite(open_league, division, player, make_user):
    team = services.register_with_new_team(player, division, "Dinkers")
    partner = make_user().player
    services.join_team(partner, team)
    assert team.memberships.count() == 2
    third = make_user().player
    with pytest.raises(services.RegistrationError, match="full"):
        services.join_team(third, team)


def test_joining_twice_is_harmless(open_league, division, player):
    team = services.register_with_new_team(player, division, "Dinkers")
    services.join_team(player, team)
    assert team.memberships.count() == 1


def test_one_team_per_league(open_league, division, player):
    services.register_with_new_team(player, division, "Dinkers")
    other = Division.objects.create(league=open_league, name="4.0")
    with pytest.raises(services.RegistrationError, match="already"):
        services.register_with_new_team(player, other, "Second")


def test_solo_registration_then_organizer_pairs(open_league, division, player, make_user):
    services.register_solo(player, division)
    assert [r.player for r in services.unpaired_players(open_league)] == [player]
    other = make_user().player
    services.register_solo(other, division)
    team = services.organizer_save_team(division, "Paired", [player, other])
    assert team.memberships.count() == 2
    assert services.unpaired_players(open_league) == []


def test_registration_closed(league, division, player):
    with pytest.raises(services.RegistrationError, match="closed"):
        services.register_solo(player, division)  # league is still a draft


def test_full_division_waitlists(open_league, division, player, make_user):
    division.max_teams = 2
    division.save()
    services.register_with_new_team(make_user().player, division, "One")
    services.register_with_new_team(make_user().player, division, "Two")
    assert services.register_with_new_team(player, division, "Three") is None
    assert Registration.objects.get(player=player).status == Registration.Status.WAITLISTED


def test_duplicate_team_name_rejected(open_league, division, player, make_user):
    services.register_with_new_team(make_user().player, division, "Dinkers")
    with pytest.raises(services.RegistrationError, match="taken"):
        services.register_with_new_team(player, division, "dinkers")


def test_withdraw_hands_captaincy_to_partner(open_league, division, player, make_user):
    team = services.register_with_new_team(player, division, "Dinkers")
    partner = make_user().player
    services.join_team(partner, team)
    services.withdraw(player, open_league)
    team.refresh_from_db()
    assert team.captain == partner
    assert Registration.objects.get(player=player).status == Registration.Status.WITHDRAWN


def test_withdraw_last_member_deletes_team(open_league, division, player):
    services.register_with_new_team(player, division, "Dinkers")
    services.withdraw(player, open_league)
    assert not division.teams.exists()


def test_organizer_can_move_team_and_change_roster(open_league, division, make_user):
    a, b, c = (make_user().player for _ in range(3))
    team = services.organizer_save_team(division, "Movers", [a, b])
    other = Division.objects.create(league=open_league, name="4.0")
    services.organizer_save_team(other, "Movers", [a, c], team=team)
    team.refresh_from_db()
    assert team.division == other
    assert set(team.memberships.values_list("player", flat=True)) == {a.id, c.id}
    assert Registration.objects.get(player=c).division == other


def test_organizer_team_size_limit(open_league, division, make_user):
    with pytest.raises(services.RegistrationError, match="at most 2"):
        services.organizer_save_team(division, "Crowd", [make_user().player for _ in range(3)])


def test_organizer_cannot_double_book_player(open_league, division, make_user):
    p = make_user().player
    services.organizer_save_team(division, "One", [p])
    with pytest.raises(services.RegistrationError, match="already on One"):
        services.organizer_save_team(division, "Two", [p])


def test_unique_slug(db):
    assert services.unique_slug("Spring League") == "spring-league"


def test_team_on_published_schedule_is_protected(open_league, division, make_team, make_game, schedule, organizer):
    from scheduling.models import Schedule

    a, b = make_team(division), make_team(division)
    make_game(a, b)
    services.organizer_delete_team(a)  # draft schedule is disposable
    assert not Schedule.objects.exists()

    c, d = make_team(division), make_team(division)
    published = Schedule.objects.create(league=open_league, version=2, status=Schedule.Status.PUBLISHED)
    from scheduling.models import Game, Night, TimeSlot
    from datetime import date, datetime, timezone

    night = Night.objects.create(schedule=published, date=date(2027, 1, 5), week_number=1)
    slot = TimeSlot.objects.create(night=night, index=0, starts_at=datetime(2027, 1, 6, tzinfo=timezone.utc))
    Game.objects.create(
        schedule=published, division=division, slot=slot, court=open_league.courts.first(),
        team_a=c, team_b=d, round_number=1,
    )
    with pytest.raises(services.RegistrationError, match="published"):
        services.organizer_delete_team(c)
    assert TeamMembership.objects.filter(team=c).exists()


def test_invited_partner_can_join_after_registration_closes(open_league, division, player, make_user):
    """Closing registration stops new teams; it must not strand half-full ones."""
    team = services.register_with_new_team(player, division, "Dinkers")
    open_league.status = League.Status.SCHEDULING
    open_league.save()
    Division.objects.filter(pk=division.pk).update(registration_open=False)

    services.join_team(make_user().player, team)
    assert team.memberships.count() == 2


@pytest.mark.parametrize("status", [League.Status.DRAFT, League.Status.COMPLETE])
def test_cannot_join_a_team_outside_the_season(open_league, division, player, make_user, status):
    team = services.register_with_new_team(player, division, "Dinkers")
    open_league.status = status
    open_league.save()
    with pytest.raises(services.RegistrationError, match="isn't taking players"):
        services.join_team(make_user().player, team)


def test_registering_in_a_second_division_says_how_to_switch(open_league, division, player):
    other = Division.objects.create(league=open_league, name="4.0")
    services.register_solo(player, division)
    with pytest.raises(services.RegistrationError, match="Withdraw.*My games"):
        services.register_with_new_team(player, other, "Switchers")


def test_approving_only_applies_to_waitlisted_players(open_league, division, player):
    services.register_solo(player, division)
    services.withdraw(player, open_league)
    old = Registration.objects.get(player=player)
    services.register_solo(player, division)
    with pytest.raises(services.RegistrationError, match="waitlist"):
        services.approve_waitlisted(old)
    old.refresh_from_db()
    assert old.status == Registration.Status.WITHDRAWN
