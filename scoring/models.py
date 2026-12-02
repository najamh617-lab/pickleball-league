"""Score submissions and their confirmation history.

The official result is copied onto `scheduling.Game` once confirmed or
overridden (`scoring.services`). Keeping the reports separate gives an audit
trail without making standings interpret report history.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from .rules import InvalidScore, validate_game_score


class ScoreReport(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending confirmation"
        CONFIRMED = "confirmed", "Confirmed"
        DISPUTED = "disputed", "Disputed"
        SUPERSEDED = "superseded", "Replaced by a newer report"
        OVERRIDDEN = "overridden", "Overridden by organizer"

    game = models.ForeignKey(
        "scheduling.Game", on_delete=models.CASCADE, related_name="score_reports"
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="score_reports"
    )
    submitting_team = models.ForeignKey(
        "leagues.Team",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="score_reports",
        help_text="Blank when an organizer set the score.",
    )
    score_a = models.PositiveSmallIntegerField()
    score_b = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    responded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="responded_score_reports",
    )
    responded_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["game"],
                condition=Q(status="pending"),
                name="one_pending_report_per_game",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.game}: {self.score_a}–{self.score_b} ({self.get_status_display()})"

    def clean(self):
        errors: list[str] = []
        if self.game_id and self.submitting_team_id:
            if self.submitting_team_id not in (self.game.team_a_id, self.game.team_b_id):
                errors.append("Only a team playing in this game can submit its score.")
        if self.game_id and self.score_a is not None and self.score_b is not None:
            league = self.game.schedule.league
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
