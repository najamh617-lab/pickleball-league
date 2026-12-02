"""Stored schedules: versions, nights, time slots, games and byes.

The scheduling *algorithm* lives in `scheduling/engine.py` (Phase 2) as pure
Python; these models only persist its output.

Foreign keys from Game to Division/Team/Court/TimeSlot use RESTRICT, not
PROTECT: deleting a team that has games is blocked, but deleting a whole
league (which cascades to its schedules and games too) still works.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q

from scoring.rules import InvalidScore, validate_game_score


class Schedule(models.Model):
    """One generated version of a league's schedule.

    Regenerating creates a new draft version instead of mutating the old one,
    so preview/regenerate/swap never touches a published schedule.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        SUPERSEDED = "superseded", "Superseded"

    league = models.ForeignKey("leagues.League", on_delete=models.CASCADE, related_name="schedules")
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    seed = models.PositiveIntegerField(default=0, help_text="Makes generation repeatable.")
    params_snapshot = models.JSONField(
        default=dict, blank=True, help_text="League settings used to generate this version."
    )
    generated_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["league", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["league", "version"], name="unique_schedule_version"),
            models.UniqueConstraint(
                fields=["league"],
                condition=Q(status="published"),
                name="one_published_schedule_per_league",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.league} v{self.version} ({self.get_status_display()})"


class Night(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        CANCELLED = "cancelled", "Cancelled (rain-out)"

    schedule = models.ForeignKey(Schedule, on_delete=models.CASCADE, related_name="nights")
    date = models.DateField()
    week_number = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SCHEDULED)
    cancel_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["date"]
        constraints = [
            models.UniqueConstraint(fields=["schedule", "date"], name="unique_night_per_schedule"),
        ]

    def __str__(self) -> str:
        return f"Week {self.week_number} – {self.date:%a %b %d}"


class TimeSlot(models.Model):
    night = models.ForeignKey(Night, on_delete=models.CASCADE, related_name="slots")
    index = models.PositiveSmallIntegerField(help_text="0-based position in the night.")
    starts_at = models.DateTimeField()

    class Meta:
        ordering = ["night__date", "index"]
        constraints = [
            models.UniqueConstraint(fields=["night", "index"], name="unique_slot_index_per_night"),
        ]

    def __str__(self) -> str:
        return f"{self.night} · slot {self.index + 1}"


class Game(models.Model):
    """One game between two teams on one court in one time slot.

    `team_a` serves first; the engine alternates A/B between cycles.
    The official result lives here; the submission/confirmation history
    lives in `scoring.ScoreReport`.
    """

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        FINAL = "final", "Final"
        FORFEIT = "forfeit", "Forfeit"
        CANCELLED = "cancelled", "Cancelled"

    class ResultSource(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed by both teams"
        OVERRIDE = "override", "Set by organizer"
        FORFEIT = "forfeit", "Forfeit"

    schedule = models.ForeignKey(Schedule, on_delete=models.CASCADE, related_name="games")
    division = models.ForeignKey("leagues.Division", on_delete=models.RESTRICT, related_name="games")
    slot = models.ForeignKey(TimeSlot, on_delete=models.RESTRICT, related_name="games")
    court = models.ForeignKey("leagues.Court", on_delete=models.RESTRICT, related_name="games")
    original_slot = models.ForeignKey(
        TimeSlot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="moved_games",
        help_text="Set when a rain-out moved this game to a make-up slot.",
    )
    team_a = models.ForeignKey("leagues.Team", on_delete=models.RESTRICT, related_name="games_as_a")
    team_b = models.ForeignKey("leagues.Team", on_delete=models.RESTRICT, related_name="games_as_b")
    cycle = models.PositiveSmallIntegerField(default=1, help_text="Which of the R round-robins.")
    round_number = models.PositiveSmallIntegerField(help_text="Round within the cycle (1-based).")

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SCHEDULED)
    score_a = models.PositiveSmallIntegerField(null=True, blank=True)
    score_b = models.PositiveSmallIntegerField(null=True, blank=True)
    winner = models.ForeignKey(
        "leagues.Team",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="games_won",
    )
    result_source = models.CharField(max_length=20, choices=ResultSource.choices, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["slot__night__date", "slot__index", "court__order"]
        constraints = [
            models.UniqueConstraint(fields=["slot", "court"], name="one_game_per_court_per_slot"),
            models.CheckConstraint(condition=~Q(team_a=F("team_b")), name="game_teams_differ"),
            # A result exists if and only if the game is final or forfeit.
            models.CheckConstraint(
                condition=(
                    Q(
                        status__in=["scheduled", "cancelled"],
                        score_a__isnull=True,
                        score_b__isnull=True,
                        winner__isnull=True,
                        result_source="",
                    )
                    | (
                        Q(
                            status__in=["final", "forfeit"],
                            score_a__isnull=False,
                            score_b__isnull=False,
                            winner__isnull=False,
                        )
                        & ~Q(result_source="")
                    )
                ),
                name="game_result_matches_status",
            ),
            # The winner is one of the two teams and has the higher score.
            models.CheckConstraint(
                condition=(
                    Q(winner__isnull=True)
                    | Q(winner=F("team_a"), score_a__gt=F("score_b"))
                    | Q(winner=F("team_b"), score_b__gt=F("score_a"))
                ),
                name="game_winner_has_higher_score",
            ),
        ]
        indexes = [
            models.Index(fields=["division", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.team_a} vs {self.team_b}"

    @property
    def is_makeup(self) -> bool:
        return self.original_slot_id is not None

    @property
    def counts_in_standings(self) -> bool:
        return self.status in (self.Status.FINAL, self.Status.FORFEIT)

    def clean(self):
        errors: list[str] = []
        league_id = self.schedule.league_id if self.schedule_id else None

        if self.division_id and league_id and self.division.league_id != league_id:
            errors.append("Division belongs to a different league.")
        if self.court_id and league_id and self.court.league_id != league_id:
            errors.append("Court belongs to a different league.")
        if self.slot_id and self.schedule_id and self.slot.night.schedule_id != self.schedule_id:
            errors.append("Time slot belongs to a different schedule.")
        for label, team_id, team_attr in (("A", self.team_a_id, "team_a"), ("B", self.team_b_id, "team_b")):
            if team_id and self.division_id and getattr(self, team_attr).division_id != self.division_id:
                errors.append(f"Team {label} isn't in this division.")

        # No team plays twice in the same slot (also guards manual swaps).
        if self.slot_id and self.team_a_id and self.team_b_id:
            teams = [self.team_a_id, self.team_b_id]
            clash = (
                Game.objects.filter(slot_id=self.slot_id)
                .exclude(pk=self.pk)
                .filter(Q(team_a_id__in=teams) | Q(team_b_id__in=teams))
                .exists()
            )
            if clash:
                errors.append("One of these teams already has a game in this time slot.")

        if self.status == self.Status.FINAL and self.schedule_id:
            league = self.schedule.league
            try:
                validate_game_score(
                    self.score_a,
                    self.score_b,
                    points_to_win=league.points_to_win,
                    win_by=league.win_by,
                )
            except InvalidScore as exc:
                errors.append(str(exc))

        if errors:
            raise ValidationError(errors)


class Bye(models.Model):
    """A round in which a team sits out (odd team counts)."""

    schedule = models.ForeignKey(Schedule, on_delete=models.CASCADE, related_name="byes")
    division = models.ForeignKey("leagues.Division", on_delete=models.RESTRICT, related_name="byes")
    team = models.ForeignKey("leagues.Team", on_delete=models.RESTRICT, related_name="byes")
    cycle = models.PositiveSmallIntegerField(default=1)
    round_number = models.PositiveSmallIntegerField()
    night = models.ForeignKey(
        Night, on_delete=models.SET_NULL, null=True, blank=True, related_name="byes"
    )

    class Meta:
        ordering = ["cycle", "round_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["schedule", "team", "cycle", "round_number"], name="one_bye_per_team_round"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.team} bye (cycle {self.cycle}, round {self.round_number})"
