"""Registration and team formation rules."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils.text import slugify

from accounts.models import Player

from .models import Division, League, Registration, Team, TeamMembership


class RegistrationError(Exception):
    """A registration or team action was refused. The message is shown to the user."""


def team_on_published_schedule(team: Team) -> bool:
    from scheduling.models import Game, Schedule

    return Game.objects.filter(
        schedule__status=Schedule.Status.PUBLISHED, team_a=team
    ).exists() or Game.objects.filter(schedule__status=Schedule.Status.PUBLISHED, team_b=team).exists()


def drop_draft_schedules_with(team: Team) -> None:
    """Draft schedules are disposable; remove any that include this team."""
    from django.db.models import Q

    from scheduling.models import Schedule

    ids = set(
        Schedule.objects.filter(league_id=team.league_id)
        .exclude(status=Schedule.Status.PUBLISHED)
        .filter(Q(games__team_a=team) | Q(games__team_b=team))
        .values_list("id", flat=True)
    )
    if ids:
        Schedule.objects.filter(id__in=ids).delete()


def unique_slug(name: str) -> str:
    base = slugify(name)[:120] or "league"
    slug, n = base, 2
    while League.objects.filter(slug=slug).exists():
        slug = f"{base}-{n}"
        n += 1
    return slug


def league_takes_registrations(league: League) -> bool:
    return league.status in (League.Status.REGISTRATION, League.Status.SCHEDULING)


def registration_is_open(division: Division) -> bool:
    return division.registration_open and league_takes_registrations(division.league)


def active_registration(player: Player, league: League) -> Registration | None:
    return (
        Registration.objects.filter(player=player, league=league)
        .exclude(status=Registration.Status.WITHDRAWN)
        .select_related("division")
        .first()
    )


def player_team(player: Player, league: League) -> Team | None:
    membership = TeamMembership.objects.filter(player=player, league=league).select_related("team").first()
    return membership.team if membership else None


def division_is_full(division: Division) -> bool:
    return division.max_teams is not None and division.teams.count() >= division.max_teams


def _ensure_registration(player: Player, division: Division, looking_for_partner: bool) -> Registration:
    existing = active_registration(player, division.league)
    if existing:
        if existing.division_id != division.id:
            raise RegistrationError(
                f"You're already registered in {existing.division.name} for this league. "
                "Withdraw on your My games page first to switch divisions."
            )
        existing.looking_for_partner = looking_for_partner
        if existing.status != Registration.Status.APPROVED and not looking_for_partner:
            existing.status = Registration.Status.APPROVED
        existing.save()
        return existing
    try:
        with transaction.atomic():
            return Registration.objects.create(
                division=division,
                player=player,
                status=Registration.Status.APPROVED,
                looking_for_partner=looking_for_partner,
            )
    except IntegrityError as exc:
        raise RegistrationError("You're already registered in this league.") from exc


@transaction.atomic
def register_with_new_team(player: Player, division: Division, team_name: str) -> Team | None:
    """Register and create a team; the player becomes captain and gets an invite link.

    Returns None when the division is full: the player is waitlisted instead.
    """
    # Lock the division so two sign-ups can't both take the last team spot.
    division = Division.objects.select_for_update().get(pk=division.pk)
    if not registration_is_open(division):
        raise RegistrationError("Registration is closed for this division.")
    if player_team(player, division.league):
        raise RegistrationError("You're already on a team in this league.")
    team_name = team_name.strip()
    if not team_name:
        raise RegistrationError("Give your team a name.")
    if division.teams.filter(name__iexact=team_name).exists():
        raise RegistrationError("That team name is taken in this division.")
    if division_is_full(division):
        registration = _ensure_registration(player, division, looking_for_partner=False)
        registration.status = Registration.Status.WAITLISTED
        registration.note = f"Wants to start team: {team_name}"[:200]
        registration.save()
        return None
    _ensure_registration(player, division, looking_for_partner=False)
    team = Team.objects.create(division=division, name=team_name, captain=player)
    TeamMembership.objects.create(team=team, player=player)
    return team


@transaction.atomic
def register_solo(player: Player, division: Division) -> Registration:
    """Register without a partner; the organizer pairs solo players."""
    if not registration_is_open(division):
        raise RegistrationError("Registration is closed for this division.")
    if player_team(player, division.league):
        raise RegistrationError("You're already on a team in this league.")
    return _ensure_registration(player, division, looking_for_partner=True)


@transaction.atomic
def join_team(player: Player, team: Team) -> Team:
    team = Team.objects.select_for_update().select_related("division__league").get(pk=team.pk)
    division = team.division
    league = division.league
    # Closing registration stops new teams, but an invited partner can still
    # fill an existing one until the season is over.
    if not league_takes_registrations(league) and league.status != League.Status.ACTIVE:
        raise RegistrationError("This league isn't taking players right now.")
    current = player_team(player, league)
    if current:
        if current.id == team.id:
            return team
        raise RegistrationError(f"You're already on {current.name} in this league.")
    if team.memberships.count() >= league.team_size:
        raise RegistrationError(f"{team.name} is already full.")
    _ensure_registration(player, division, looking_for_partner=False)
    TeamMembership.objects.create(team=team, player=player)
    return team


def approve_waitlisted(registration: Registration) -> None:
    """Take a player off the waitlist so the organizer can put them on a team."""
    if registration.status != Registration.Status.WAITLISTED:
        raise RegistrationError(f"{registration.player} isn't on the waitlist.")
    registration.status = Registration.Status.APPROVED
    registration.looking_for_partner = True
    registration.save()


def registrations_without_team(player: Player) -> list[Registration]:
    """Leagues this player signed up for but has no team in yet, waitlists included."""
    on_team = TeamMembership.objects.filter(player=player).values_list("league_id", flat=True)
    return list(
        Registration.objects.filter(player=player)
        .exclude(status=Registration.Status.WITHDRAWN)
        .exclude(league__status=League.Status.COMPLETE)
        .exclude(league_id__in=on_team)
        .select_related("league", "division")
    )


@transaction.atomic
def withdraw(player: Player, league: League) -> None:
    """Leave the league before the schedule exists."""
    team = player_team(player, league)
    if team and team_on_published_schedule(team):
        raise RegistrationError("Your team is already on the schedule. Ask the organizer to make changes.")
    TeamMembership.objects.filter(player=player, league=league).delete()
    if team and not team.memberships.exists():
        drop_draft_schedules_with(team)
        team.delete()
    elif team and team.captain_id == player.id:
        next_member = team.memberships.first()
        team.captain = next_member.player if next_member else None
        team.save(update_fields=["captain"])
    Registration.objects.filter(player=player, league=league).exclude(
        status=Registration.Status.WITHDRAWN
    ).update(status=Registration.Status.WITHDRAWN)


# --------------------------------------------------------------------------
# Organizer team management
# --------------------------------------------------------------------------


@transaction.atomic
def organizer_save_team(
    division: Division, name: str, players: list[Player], team: Team | None = None
) -> Team:
    """Create a team or replace its roster. Players are registered automatically."""
    league = division.league
    name = name.strip()
    if not name:
        raise RegistrationError("The team needs a name.")
    if len(players) > league.team_size:
        raise RegistrationError(f"A team can have at most {league.team_size} player(s).")
    if len({p.id for p in players}) != len(players):
        raise RegistrationError("A player can only be listed once.")
    clash = division.teams.filter(name__iexact=name)
    if team:
        clash = clash.exclude(pk=team.pk)
    if clash.exists():
        raise RegistrationError("That team name is taken in this division.")

    for player in players:
        other = player_team(player, league)
        if other and (team is None or other.id != team.id):
            raise RegistrationError(f"{player} is already on {other.name}.")
        registration = active_registration(player, league)
        if registration and registration.division_id != division.id:
            registration.status = Registration.Status.WITHDRAWN
            registration.save()
        _ensure_registration(player, division, looking_for_partner=False)

    if team is None:
        team = Team.objects.create(division=division, name=name, captain=players[0] if players else None)
    else:
        if team.division_id != division.id:
            if team_on_published_schedule(team):
                raise RegistrationError("A scheduled team can't change division.")
            drop_draft_schedules_with(team)
        team.name = name
        team.division = division
        team.save()
        team.memberships.exclude(player__in=players).delete()
    existing = set(team.memberships.values_list("player_id", flat=True))
    for player in players:
        if player.id not in existing:
            TeamMembership.objects.create(team=team, player=player)
    if team.captain_id not in {p.id for p in players}:
        team.captain = players[0] if players else None
        team.save(update_fields=["captain"])
    return team


@transaction.atomic
def organizer_delete_team(team: Team) -> None:
    if team_on_published_schedule(team):
        raise RegistrationError("This team is on the published schedule, so it can't be deleted.")
    drop_draft_schedules_with(team)
    team.delete()


def unpaired_players(league: League) -> list[Registration]:
    on_team = TeamMembership.objects.filter(league=league).values_list("player_id", flat=True)
    return list(
        Registration.objects.filter(league=league)
        .exclude(status=Registration.Status.WITHDRAWN)
        .exclude(player_id__in=on_team)
        .select_related("player__user", "division")
    )
