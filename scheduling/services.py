"""Database-facing scheduling operations. Views call these; the algorithm
itself stays in `engine.py`."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from leagues import calendar
from leagues.models import Court, League

from . import engine
from .feasibility import FeasibilityReport, Fix, check_feasibility
from .models import Bye, Game, Night, Schedule, TimeSlot


class SchedulingError(Exception):
    """A scheduling action was refused. The message is shown to the organizer."""


# --------------------------------------------------------------------------
# Parameters and feasibility
# --------------------------------------------------------------------------


def active_courts(league: League) -> list[Court]:
    return list(league.courts.filter(is_active=True).order_by("order", "id"))


def league_params(league: League, seed: int = 0) -> engine.ScheduleParams:
    return engine.ScheduleParams(
        nights=len(league.play_dates()),
        slots_per_night=league.slots_per_night,
        court_ids=tuple(c.id for c in active_courts(league)),
        matchups_per_pair=league.matchups_per_pair,
        max_games_per_night=league.max_games_per_night,
        seed=seed,
    )


# Everything that shapes a generated schedule, with the words organizers see
# when it changes. Stored on each schedule so a draft built from old settings
# can't be published by accident.
SCHEDULE_INPUT_LABELS = {
    "dates": "play dates",
    "game_times": "game times",
    "courts": "courts",
    "matchups_per_pair": "times each pair plays",
    "max_games_per_night": "games per night",
    "teams": "teams",
}


def schedule_inputs(league: League) -> dict:
    """JSON-safe snapshot of the settings and teams a schedule is built from."""
    times = calendar.slot_start_times(
        league.start_time, league.slots_per_night, league.slot_minutes, league.changeover_minutes
    )
    return {
        "dates": [d.isoformat() for d in league.play_dates()],
        "game_times": [league.timezone, *(t.isoformat() for t in times)],
        "courts": [c.id for c in active_courts(league)],
        "matchups_per_pair": league.matchups_per_pair,
        "max_games_per_night": league.max_games_per_night,
        "teams": {
            str(division.id): sorted(division.teams.values_list("id", flat=True))
            for division in league.divisions.order_by("id")
        },
    }


def schedule_changes(schedule: Schedule) -> list[str]:
    """What changed in the league since this schedule was built (empty = current).

    Manual swaps and moves don't count: they edit the schedule, not its inputs.
    """
    built_from = (schedule.params_snapshot or {}).get("inputs")
    if built_from is None:  # built before inputs were recorded
        return ["league settings"]
    current = schedule_inputs(schedule.league)
    return [label for key, label in SCHEDULE_INPUT_LABELS.items() if built_from.get(key) != current[key]]


def team_counts(league: League, actual: bool) -> dict[str, int]:
    divisions = league.divisions.all()
    if actual:
        return {d.name: d.teams.count() for d in divisions}
    return {d.name: d.expected_teams for d in divisions}


def feasibility_for(league: League, actual: bool = True) -> FeasibilityReport:
    return check_feasibility(team_counts(league, actual), league_params(league))


@dataclass(frozen=True)
class FixOption:
    """A fix translated into league terms, ready to apply with one click."""

    kind: str
    value: int
    label: str


def _minutes(t) -> int:
    return t.hour * 60 + t.minute


def fix_options(league: League, fixes: list[Fix]) -> list[FixOption]:
    options: list[FixOption] = []
    per_week = max(len(league.play_weekdays), 1)
    for fix in fixes:
        if fix.kind == "nights":
            weeks = league.num_weeks
            while len(calendar.play_dates(league.start_date, weeks, league.play_weekdays)) < fix.suggested:
                weeks += 1
            options.append(FixOption("num_weeks", weeks, f"Extend the league to {weeks} weeks ({weeks * per_week} nights)"))
        elif fix.kind == "courts":
            options.append(FixOption("courts", fix.suggested, f"Use {fix.suggested} courts instead of {fix.current}"))
        elif fix.kind == "slots_per_night":
            slots = fix.suggested
            needed = slots * league.slot_minutes + (slots - 1) * league.changeover_minutes
            end = _minutes(league.start_time) + needed
            if end < 24 * 60:
                options.append(
                    FixOption("end_minutes", end, f"Play until {end // 60 % 12 or 12}:{end % 60:02d} {'pm' if end >= 720 else 'am'} ({slots} games per court)")
                )
            window = _minutes(league.end_time) - _minutes(league.start_time)
            shorter = (window - (slots - 1) * league.changeover_minutes) // slots
            if shorter >= 10:
                options.append(FixOption("slot_minutes", shorter, f"Shorten game slots to {shorter} minutes ({slots} games per court)"))
        elif fix.kind == "max_games_per_night":
            options.append(FixOption("max_games_per_night", fix.suggested, f"Allow {fix.suggested} games per night"))
        elif fix.kind == "matchups_per_pair":
            times = "once" if fix.suggested == 1 else f"{fix.suggested} times"
            options.append(FixOption("matchups_per_pair", fix.suggested, f"Teams play each other {times} instead of {fix.current}"))
    return options


@transaction.atomic
def apply_fix(league: League, kind: str, value: int) -> None:
    if value < 1:
        raise SchedulingError("Invalid fix.")
    if kind == "num_weeks":
        league.num_weeks = min(value, 52)
    elif kind == "courts":
        set_court_count(league, min(value, 40))
        return
    elif kind == "end_minutes":
        if value >= 24 * 60:
            raise SchedulingError("That would run past midnight.")
        league.end_time = league.end_time.replace(hour=value // 60, minute=value % 60)
    elif kind == "slot_minutes":
        league.slot_minutes = max(value, 5)
    elif kind == "max_games_per_night":
        league.max_games_per_night = value
    elif kind == "matchups_per_pair":
        league.matchups_per_pair = value
    else:
        raise SchedulingError("Unknown fix.")
    league.full_clean()
    league.save()


def set_court_count(league: League, count: int) -> None:
    """Make exactly `count` courts active, reusing existing ones first."""
    courts = list(league.courts.order_by("order", "id"))
    for i, court in enumerate(courts):
        should_be_active = i < count
        if court.is_active != should_be_active:
            court.is_active = should_be_active
            court.save(update_fields=["is_active"])
    existing_names = {c.name for c in courts}
    n = len(courts)
    while n < count:
        n += 1
        name = f"Court {n}"
        while name in existing_names:
            name += "'"
        Court.objects.create(league=league, name=name, order=n)


# --------------------------------------------------------------------------
# Generate / publish
# --------------------------------------------------------------------------


def published_schedule(league: League) -> Schedule | None:
    return league.schedules.filter(status=Schedule.Status.PUBLISHED).first()


def latest_draft(league: League) -> Schedule | None:
    return league.schedules.filter(status=Schedule.Status.DRAFT).order_by("-version").first()


def schedule_has_results(schedule: Schedule | None) -> bool:
    if schedule is None:
        return False
    return (
        schedule.games.exclude(status=Game.Status.SCHEDULED).exists()
        or schedule.games.filter(score_reports__isnull=False).exists()
    )


def slot_datetimes(league: League, day) -> list[datetime]:
    tz = ZoneInfo(league.timezone)
    times = calendar.slot_start_times(
        league.start_time, league.slots_per_night, league.slot_minutes, league.changeover_minutes
    )
    return [datetime.combine(day, t, tzinfo=tz) for t in times]


@transaction.atomic
def generate_schedule(league: League, seed: int | None = None) -> Schedule:
    """Build a new draft schedule version from the league's current teams."""
    league = League.objects.select_for_update().get(pk=league.pk)
    if schedule_has_results(published_schedule(league)):
        raise SchedulingError(
            "Games already have scores, so the schedule can't be regenerated. "
            "Move or swap individual games instead."
        )

    divisions = list(league.divisions.prefetch_related("teams"))
    if not divisions:
        raise SchedulingError("Add at least one division first.")
    division_teams = {}
    for division in divisions:
        team_ids = [t.id for t in division.teams.all()]
        if len(team_ids) < 2:
            raise SchedulingError(
                f"Division {division.name} has {len(team_ids)} team(s). It needs at least 2, "
                "or remove the division."
            )
        division_teams[division.id] = team_ids

    seed = seed if seed is not None else secrets.randbelow(1_000_000) + 1
    params = league_params(league, seed=seed)
    try:
        result = engine.generate_schedule(division_teams, params)
    except engine.ScheduleError as exc:
        raise SchedulingError(str(exc)) from exc

    # Older drafts are disposable; only the latest draft and the published schedule are kept.
    league.schedules.exclude(status=Schedule.Status.PUBLISHED).delete()
    version = (league.schedules.aggregate(v=Max("version"))["v"] or 0) + 1
    schedule = Schedule.objects.create(
        league=league,
        version=version,
        seed=seed,
        params_snapshot={
            "nights": params.nights,
            "slots_per_night": params.slots_per_night,
            "courts": len(params.court_ids),
            "matchups_per_pair": params.matchups_per_pair,
            "max_games_per_night": params.max_games_per_night,
            "team_counts": {d.name: len(division_teams[d.id]) for d in divisions},
            "inputs": schedule_inputs(league),
        },
    )

    nights: list[Night] = []
    slots: dict[tuple[int, int], TimeSlot] = {}
    for index, day in enumerate(league.play_dates()):
        night = Night.objects.create(
            schedule=schedule, date=day, week_number=calendar.week_number(league.start_date, day)
        )
        nights.append(night)
        for slot_index, starts_at in enumerate(slot_datetimes(league, day)):
            slots[(index, slot_index)] = TimeSlot(night=night, index=slot_index, starts_at=starts_at)
    TimeSlot.objects.bulk_create(slots.values())

    Game.objects.bulk_create(
        Game(
            schedule=schedule,
            division_id=g.division_id,
            slot=slots[(g.night_index, g.slot_index)],
            court_id=g.court_id,
            team_a_id=g.team_a,
            team_b_id=g.team_b,
            cycle=g.cycle,
            round_number=g.round_number,
        )
        for g in result.games
    )
    Bye.objects.bulk_create(
        Bye(
            schedule=schedule,
            division_id=b.division_id,
            team_id=b.team_id,
            cycle=b.cycle,
            round_number=b.round_number,
            night=nights[b.night_index],
        )
        for b in result.byes
    )
    if league.status in (League.Status.DRAFT, League.Status.REGISTRATION):
        league.status = League.Status.SCHEDULING
        league.save(update_fields=["status", "updated_at"])
    return schedule


@transaction.atomic
def publish_schedule(schedule: Schedule) -> Schedule:
    schedule = Schedule.objects.select_for_update().get(pk=schedule.pk)
    if schedule.status != Schedule.Status.DRAFT:
        raise SchedulingError("Only a draft schedule can be published.")
    changed = schedule_changes(schedule)
    if changed:
        raise SchedulingError(
            f"This draft was built before the {', '.join(changed)} changed. "
            "Regenerate it, then publish."
        )
    league = schedule.league
    current = published_schedule(league)
    if current and schedule_has_results(current):
        raise SchedulingError("The published schedule already has scores and can't be replaced.")
    # The old published version has no results (checked above), so it can go.
    league.schedules.filter(status=Schedule.Status.PUBLISHED).delete()
    schedule.status = Schedule.Status.PUBLISHED
    schedule.published_at = timezone.now()
    schedule.save(update_fields=["status", "published_at"])
    league.status = League.Status.ACTIVE
    league.save(update_fields=["status", "updated_at"])
    league.divisions.update(registration_open=False)
    return schedule


# --------------------------------------------------------------------------
# Manual edits
# --------------------------------------------------------------------------


def _editable(game: Game) -> None:
    if game.status != Game.Status.SCHEDULED or game.score_reports.exists():
        raise SchedulingError(f"{game} already has a score and can't be moved.")


def _teams_busy(slot: TimeSlot, teams: set[int], exclude: set[int]) -> bool:
    return (
        Game.objects.filter(slot=slot)
        .exclude(pk__in=exclude)
        .exclude(status=Game.Status.CANCELLED)
        .filter(Q(team_a_id__in=teams) | Q(team_b_id__in=teams))
        .exists()
    )


@transaction.atomic
def swap_games(first: Game, second: Game) -> None:
    """Swap the matchups of two games, keeping each game's slot and court.

    Swapping the matchup (rather than the slot/court) keeps the
    one-game-per-court-per-slot constraint satisfied at every step.
    """
    first = Game.objects.select_for_update().get(pk=first.pk)
    second = Game.objects.select_for_update().get(pk=second.pk)
    if first.schedule_id != second.schedule_id:
        raise SchedulingError("Both games must be in the same schedule.")
    if first.pk == second.pk:
        raise SchedulingError("Pick a different game to swap with.")
    _editable(first)
    _editable(second)
    exclude = {first.pk, second.pk}
    if _teams_busy(first.slot, {second.team_a_id, second.team_b_id}, exclude) or _teams_busy(
        second.slot, {first.team_a_id, first.team_b_id}, exclude
    ):
        raise SchedulingError("That swap would make a team play twice in the same time slot.")
    fields = ["division_id", "team_a_id", "team_b_id", "cycle", "round_number"]
    a_values = {f: getattr(first, f) for f in fields}
    for f in fields:
        setattr(first, f, getattr(second, f))
        setattr(second, f, a_values[f])
    first.save()
    second.save()


@transaction.atomic
def move_game(game: Game, slot: TimeSlot, court: Court) -> None:
    game = Game.objects.select_for_update().get(pk=game.pk)
    _editable(game)
    if slot.night.schedule_id != game.schedule_id or court.league_id != game.schedule.league_id:
        raise SchedulingError("That spot isn't part of this schedule.")
    if slot.night.status == Night.Status.CANCELLED:
        raise SchedulingError("That night is cancelled.")
    if Game.objects.filter(slot=slot, court=court).exclude(pk=game.pk).exists():
        raise SchedulingError("That court is already taken in that time slot.")
    if _teams_busy(slot, {game.team_a_id, game.team_b_id}, {game.pk}):
        raise SchedulingError("One of these teams already plays in that time slot.")
    game.slot = slot
    game.court = court
    game.save()


def open_cells(schedule: Schedule) -> list[tuple[TimeSlot, Court]]:
    courts = active_courts(schedule.league)
    taken = set(Game.objects.filter(schedule=schedule).values_list("slot_id", "court_id"))
    cells = []
    for slot in TimeSlot.objects.filter(night__schedule=schedule, night__status=Night.Status.SCHEDULED).select_related("night"):
        for court in courts:
            if (slot.id, court.id) not in taken:
                cells.append((slot, court))
    return cells


# --------------------------------------------------------------------------
# Rain-outs
# --------------------------------------------------------------------------


@dataclass
class RainoutPlan:
    moves: dict[int, tuple[int, int, int]]  # game id -> (night id, slot index, court id)
    unplaced: list[Game]
    extra_slots: int

    @property
    def ok(self) -> bool:
        return not self.unplaced


def plan_rainout(night: Night, extra_slots: int = 0) -> RainoutPlan:
    """Where each game of `night` would go, using free court-slots on later nights.

    `extra_slots` adds that many slots to the end of every later night (the
    organizer's choice when there isn't enough room). Nothing is written.
    """
    schedule = night.schedule
    courts = active_courts(schedule.league)
    to_move = list(
        Game.objects.filter(slot__night=night, status=Game.Status.SCHEDULED).order_by("slot__index", "court__order")
    )
    later = list(
        schedule.nights.filter(date__gt=night.date, status=Night.Status.SCHEDULED).prefetch_related("slots")
    )
    night_index = {n.id: i for i, n in enumerate(later)}
    taken: set[tuple[int, int, int]] = set()
    busy: dict[tuple[int, int], set[int]] = {}
    for g in Game.objects.filter(slot__night__in=later).select_related("slot"):
        key = (night_index[g.slot.night_id], g.slot.index)
        taken.add((*key, g.court_id))
        if g.status != Game.Status.CANCELLED:
            busy.setdefault(key, set()).update((g.team_a_id, g.team_b_id))

    cells = []
    for n in later:
        slot_count = max((s.index for s in n.slots.all()), default=-1) + 1 + extra_slots
        for slot_index in range(slot_count):
            for court in courts:
                key = (night_index[n.id], slot_index, court.id)
                if key not in taken:
                    cells.append(engine.Cell(*key))

    placements, unplaced = engine.place_makeups(
        [engine.MakeupGame(g.id, g.team_a_id, g.team_b_id) for g in to_move], cells, busy
    )
    by_id = {g.id: g for g in to_move}
    return RainoutPlan(
        moves={gid: (later[c.night_index].id, c.slot_index, c.court_id) for gid, c in placements.items()},
        unplaced=[by_id[m.key] for m in unplaced],
        extra_slots=extra_slots,
    )


def extra_slots_needed(night: Night, limit: int = 6) -> int | None:
    """Fewest extra slots per later night that fit every make-up, or None."""
    for extra in range(0, limit + 1):
        if plan_rainout(night, extra).ok:
            return extra
    return None


@transaction.atomic
def cancel_night(night: Night, reason: str = "", extra_slots: int = 0) -> RainoutPlan:
    """Cancel a night and move its unplayed games into make-up spots.

    All-or-nothing: if any game can't be placed, nothing changes and
    SchedulingError explains how many extra slots would be needed.
    """
    night = Night.objects.select_for_update().select_related("schedule__league").get(pk=night.pk)
    if night.status == Night.Status.CANCELLED:
        raise SchedulingError("That night is already cancelled.")
    plan = plan_rainout(night, extra_slots)
    if not plan.ok:
        needed = extra_slots_needed(night)
        if needed is None:
            raise SchedulingError(
                f"{len(plan.unplaced)} game(s) can't be made up in the remaining nights. "
                "Cancel those games individually or extend the league first."
            )
        raise SchedulingError(
            f"{len(plan.unplaced)} game(s) don't fit in the remaining open court time. "
            f"Adding {needed} game slot(s) to the end of each remaining night would fit them all."
        )

    league = night.schedule.league
    step = timedelta(minutes=league.slot_minutes + league.changeover_minutes)
    slot_cache: dict[tuple[int, int], TimeSlot] = {
        (s.night_id, s.index): s for s in TimeSlot.objects.filter(night__schedule=night.schedule)
    }
    for game_id, (night_id, slot_index, court_id) in plan.moves.items():
        slot = slot_cache.get((night_id, slot_index))
        if slot is None:
            # Create the extra slot (and any gap before it) at the end of that night.
            last = max(s for (nid, s) in slot_cache if nid == night_id)
            base = slot_cache[(night_id, last)]
            for index in range(last + 1, slot_index + 1):
                slot_cache[(night_id, index)] = TimeSlot.objects.create(
                    night_id=night_id, index=index, starts_at=base.starts_at + step * (index - last)
                )
            slot = slot_cache[(night_id, slot_index)]
        game = Game.objects.get(pk=game_id)
        game.original_slot_id = game.original_slot_id or game.slot_id
        game.slot = slot
        game.court_id = court_id
        game.save()

    night.status = Night.Status.CANCELLED
    night.cancel_reason = reason[:200]
    night.save(update_fields=["status", "cancel_reason"])
    return plan
