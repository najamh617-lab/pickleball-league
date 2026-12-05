"""Shape schedule data for templates (read-only queries, no business rules)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from django.db.models import Prefetch, Q
from django.utils import timezone

from leagues.models import Court, League
from scoring.models import ScoreReport

from .models import Game, Night, Schedule, TimeSlot

GAME_RELATED = (
    "team_a", "team_b", "winner", "court", "division", "slot__night", "original_slot__night", "schedule__league",
)


def game_phase(game: Game, now) -> str:
    """Where an unscored game is in its evening: upcoming, playing or awaiting a score."""
    if game.slot.starts_at > now:
        return "upcoming"
    if game.slot.starts_at + timedelta(minutes=game.schedule.league.slot_minutes) > now:
        return "playing"
    return "awaiting"


def games_with_pending(queryset):
    """Attach `pending` (the open ScoreReport or None) and `phase` to each game."""
    games = list(
        queryset.select_related(*GAME_RELATED).prefetch_related(
            Prefetch(
                "score_reports",
                queryset=ScoreReport.objects.filter(status=ScoreReport.Status.PENDING),
                to_attr="pending_reports",
            )
        )
    )
    now = timezone.now()
    for game in games:
        game.pending = game.pending_reports[0] if game.pending_reports else None
        game.phase = game_phase(game, now)
    return games


@dataclass
class SlotRow:
    slot: TimeSlot
    cells: list  # Game | None per court


@dataclass
class NightGrid:
    night: Night
    courts: list[Court]
    rows: list[SlotRow] = field(default_factory=list)
    byes: list = field(default_factory=list)

    @property
    def game_count(self) -> int:
        return sum(1 for row in self.rows for cell in row.cells if cell)


def courts_for(schedule: Schedule) -> list[Court]:
    used = Game.objects.filter(schedule=schedule).values_list("court_id", flat=True)
    return list(
        Court.objects.filter(league=schedule.league).filter(Q(is_active=True) | Q(id__in=used)).order_by("order", "id")
    )


def night_grids(schedule: Schedule, nights=None) -> list[NightGrid]:
    nights = list(nights if nights is not None else schedule.nights.all())
    courts = courts_for(schedule)
    slots = TimeSlot.objects.filter(night__in=nights).order_by("index")
    games = games_with_pending(Game.objects.filter(slot__night__in=nights))
    by_cell = {(g.slot_id, g.court_id): g for g in games}
    byes_by_night: dict[int, list] = {}
    for bye in schedule.byes.filter(night__in=nights).select_related("team", "division"):
        byes_by_night.setdefault(bye.night_id, []).append(bye)

    grids = {n.id: NightGrid(night=n, courts=courts, byes=byes_by_night.get(n.id, [])) for n in nights}
    for slot in slots:
        cells = [by_cell.get((slot.id, c.id)) for c in courts]
        grids[slot.night_id].rows.append(SlotRow(slot=slot, cells=cells))
    for grid in grids.values():
        # Hide trailing empty rows on cancelled nights (their games moved).
        if grid.night.status == Night.Status.CANCELLED:
            grid.rows = [r for r in grid.rows if any(r.cells)]
    return [grids[n.id] for n in nights]


def featured_night(schedule: Schedule) -> tuple[Night | None, str]:
    """The night the spectator board should show, with a label."""
    today = timezone.localdate()
    nights = schedule.nights.order_by("date")
    tonight = nights.filter(date=today).first()
    if tonight:
        return tonight, "Tonight"
    upcoming = nights.filter(date__gt=today, status=Night.Status.SCHEDULED).first()
    if upcoming:
        return upcoming, "Next up"
    return nights.last(), "Most recent"


def team_games(schedule: Schedule, team_ids):
    return games_with_pending(
        Game.objects.filter(schedule=schedule).filter(Q(team_a_id__in=team_ids) | Q(team_b_id__in=team_ids))
    )


def published_for(league: League) -> Schedule | None:
    return league.schedules.filter(status=Schedule.Status.PUBLISHED).first()
