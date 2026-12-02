"""League structure: leagues, courts, divisions, registrations and teams."""

from __future__ import annotations

import secrets
from datetime import date
from zoneinfo import available_timezones

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from scoring.rules import ALLOWED_WIN_BY
from scoring.tiebreakers import default_tiebreakers, validate_tiebreakers

from . import calendar

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class League(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        REGISTRATION = "registration", "Registration open"
        SCHEDULING = "scheduling", "Building schedule"
        ACTIVE = "active", "In progress"
        COMPLETE = "complete", "Complete"

    class TeamSize(models.IntegerChoices):
        SINGLES = 1, "Singles"
        DOUBLES = 2, "Doubles"

    # Ownership. Organizer rights are per league, never site-wide.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="owned_leagues"
    )
    co_organizers = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="co_organized_leagues"
    )

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True)
    timezone = models.CharField(max_length=64, default="America/Chicago")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)

    # Time frame.
    start_date = models.DateField()
    num_weeks = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(52)]
    )
    play_weekdays = models.JSONField(
        default=list, help_text="Play nights as weekday numbers: 0=Mon … 6=Sun."
    )
    start_time = models.TimeField(help_text="When the first game of the night starts.")
    end_time = models.TimeField(help_text="When the last game of the night must finish.")
    slot_minutes = models.PositiveSmallIntegerField(
        default=30, validators=[MinValueValidator(5), MaxValueValidator(240)]
    )
    changeover_minutes = models.PositiveSmallIntegerField(
        default=0,
        validators=[MaxValueValidator(60)],
        help_text="Gap between games on the same court.",
    )
    max_games_per_night = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Total games across all courts per night. Blank = use every court-slot.",
    )

    # Format.
    matchups_per_pair = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(6)],
        help_text="How many times each pair of teams plays each other (R).",
    )
    team_size = models.PositiveSmallIntegerField(
        choices=TeamSize.choices, default=TeamSize.DOUBLES
    )
    points_to_win = models.PositiveSmallIntegerField(
        default=11, validators=[MinValueValidator(5), MaxValueValidator(25)]
    )
    win_by = models.PositiveSmallIntegerField(
        default=2, choices=[(n, str(n)) for n in ALLOWED_WIN_BY]
    )
    forfeit_winner_score = models.PositiveSmallIntegerField(default=11)
    forfeit_loser_score = models.PositiveSmallIntegerField(default=0)
    tiebreakers = models.JSONField(
        default=default_tiebreakers, help_text="Ordered ranking rules for standings."
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date", "name"]

    def __str__(self) -> str:
        return self.name

    # --- Validation -------------------------------------------------------

    def clean(self):
        errors: dict[str, list[str]] = {}

        weekdays = self.play_weekdays
        if (
            not isinstance(weekdays, list)
            or not weekdays
            or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in weekdays)
        ):
            errors.setdefault("play_weekdays", []).append(
                "Pick at least one play night (weekday numbers 0–6)."
            )
        elif len(set(weekdays)) != len(weekdays):
            errors.setdefault("play_weekdays", []).append("Each play night can only be listed once.")

        if self.start_time and self.end_time:
            if self.end_time <= self.start_time:
                errors.setdefault("end_time", []).append("End time must be after start time.")
            elif self.slots_per_night < 1:
                errors.setdefault("end_time", []).append(
                    "The nightly window is too short for even one game."
                )

        if self.timezone not in available_timezones():
            errors.setdefault("timezone", []).append("Unknown time zone.")

        try:
            validate_tiebreakers(self.tiebreakers)
        except ValueError as exc:
            errors.setdefault("tiebreakers", []).append(str(exc))

        if self.forfeit_winner_score <= self.forfeit_loser_score:
            errors.setdefault("forfeit_winner_score", []).append(
                "The forfeit winner's score must be higher than the loser's."
            )

        if errors:
            raise ValidationError(errors)

    # --- Derived values ---------------------------------------------------

    @property
    def slots_per_night(self) -> int:
        return calendar.slots_per_night(
            self.start_time, self.end_time, self.slot_minutes, self.changeover_minutes
        )

    def play_dates(self) -> list[date]:
        return calendar.play_dates(self.start_date, self.num_weeks, self.play_weekdays)

    @property
    def play_nights_display(self) -> str:
        return ", ".join(WEEKDAY_NAMES[d] for d in sorted(self.play_weekdays or []))

    def is_organizer(self, user) -> bool:
        """Server-side permission check used by every organizer view."""
        if not getattr(user, "is_authenticated", False):
            return False
        if user.pk == self.owner_id:
            return True
        return self.co_organizers.filter(pk=user.pk).exists()


class Court(models.Model):
    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="courts")
    name = models.CharField(max_length=40)
    order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["league", "name"], name="unique_court_name_per_league"),
        ]

    def __str__(self) -> str:
        return self.name


class Division(models.Model):
    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="divisions")
    name = models.CharField(max_length=40, help_text="Skill level, e.g. 3.5 or 4.0+.")
    order = models.PositiveSmallIntegerField(default=0)
    expected_teams = models.PositiveSmallIntegerField(
        default=4,
        validators=[MinValueValidator(2)],
        help_text="Used for the feasibility check before registration closes.",
    )
    max_teams = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(2)]
    )
    registration_open = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "name"], name="unique_division_name_per_league"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.league.name} – {self.name}"


def new_invite_token() -> str:
    return secrets.token_urlsafe(16)


class _LeagueScopedMixin(models.Model):
    """Copies the league id down from a parent so the DB can enforce
    one-per-league uniqueness. `league` is never edited directly."""

    league = models.ForeignKey(League, on_delete=models.CASCADE, editable=False, related_name="+")

    class Meta:
        abstract = True

    def _sync_league(self):  # pragma: no cover - overridden
        raise NotImplementedError

    def full_clean(self, *args, **kwargs):
        self._sync_league()
        super().full_clean(*args, **kwargs)

    def validate_constraints(self, exclude=None):
        # `league` is never a form field, so ModelForms (including the admin)
        # pass it in `exclude`, and Django then skips every constraint that
        # mentions it. Those are exactly the one-per-league rules, so a
        # duplicate would reach the database as an IntegrityError (a 500).
        # The value is derived, never user input, so always check them.
        self._sync_league()
        if exclude:
            exclude = set(exclude) - {"league"}
        super().validate_constraints(exclude=exclude)

    def save(self, *args, **kwargs):
        self._sync_league()
        super().save(*args, **kwargs)


class Registration(_LeagueScopedMixin):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending approval"
        APPROVED = "approved", "Approved"
        WAITLISTED = "waitlisted", "Waitlisted"
        WITHDRAWN = "withdrawn", "Withdrawn"

    division = models.ForeignKey(Division, on_delete=models.CASCADE, related_name="registrations")
    player = models.ForeignKey(
        "accounts.Player", on_delete=models.CASCADE, related_name="registrations"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    looking_for_partner = models.BooleanField(
        default=False, help_text="Registered alone; the organizer will pair them."
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "player"],
                condition=~Q(status="withdrawn"),
                name="one_active_registration_per_league",
                violation_error_message="This player is already registered in this league.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.player} → {self.division.name}"

    def _sync_league(self):
        if self.division_id:
            self.league_id = self.division.league_id


class Team(_LeagueScopedMixin):
    division = models.ForeignKey(Division, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=60)
    captain = models.ForeignKey(
        "accounts.Player",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="captained_teams",
    )
    invite_token = models.CharField(
        max_length=32, unique=True, default=new_invite_token, editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["division", "name"], name="unique_team_name_per_division"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def _sync_league(self):
        if self.division_id:
            self.league_id = self.division.league_id

    def clean(self):
        # Enforced on the model (not only in leagues.services) so the admin
        # follows the same rule. Moving a team after it is scheduled would
        # leave its games and its players' registrations behind.
        if not self.pk or not self.division_id:
            return
        previous = Team.objects.filter(pk=self.pk).values_list("division_id", "league_id").first()
        if previous is None or previous[0] == self.division_id:
            return
        if previous[1] != self.division.league_id:
            raise ValidationError({"division": "A team can't move to a different league."})
        from scheduling.models import Game, Schedule

        on_published = Game.objects.filter(
            Q(team_a_id=self.pk) | Q(team_b_id=self.pk),
            schedule__status=Schedule.Status.PUBLISHED,
        ).exists()
        if on_published:
            raise ValidationError(
                {"division": "This team is on the published schedule, so it can't change division."}
            )

    @property
    def is_full(self) -> bool:
        return self.memberships.count() >= self.division.league.team_size


class TeamMembership(_LeagueScopedMixin):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    player = models.ForeignKey(
        "accounts.Player", on_delete=models.CASCADE, related_name="memberships"
    )
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["joined_at"]
        constraints = [
            # A10: one team per player per league, so nobody is double-booked.
            models.UniqueConstraint(
                fields=["league", "player"],
                name="one_team_per_player_per_league",
                violation_error_message="This player is already on a team in this league.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.player} on {self.team}"

    def _sync_league(self):
        # Use the attached Team object, not just team_id: in the admin's
        # "add team" page the parent team isn't saved yet while its member
        # rows are validated. Read through the division because that team
        # may not have synced its own league yet.
        team = self.team if self.team_id or "team" in self._state.fields_cache else None
        if team is not None and team.division_id:
            self.league_id = team.division.league_id

    def clean(self):
        # Team size comes from the league setting, so singles needs no schema change.
        if self.team_id:
            limit = self.team.division.league.team_size
            others = self.team.memberships.exclude(pk=self.pk).count()
            if others >= limit:
                raise ValidationError(
                    f"{self.team.name} already has {limit} player{'s' if limit != 1 else ''}."
                )
