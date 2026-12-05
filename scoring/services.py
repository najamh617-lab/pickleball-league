"""Score submission, confirmation, overrides and standings queries."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from leagues.models import Division, League, Team, TeamMembership
from scheduling.models import Game, Schedule

from .models import ScoreReport
from .rules import InvalidScore, validate_game_score
from .standings import GameRecord, StandingRow, compute_standings


class ScoringError(Exception):
    """A scoring action was refused. The message is shown to the user."""


# --------------------------------------------------------------------------
# Who's who
# --------------------------------------------------------------------------


def user_team_in_game(user, game: Game) -> Team | None:
    """The team this user plays for in this game, if any."""
    if not getattr(user, "is_authenticated", False):
        return None
    membership = (
        TeamMembership.objects.filter(player__user=user, team_id__in=(game.team_a_id, game.team_b_id))
        .select_related("team")
        .first()
    )
    return membership.team if membership else None


def pending_report(game: Game) -> ScoreReport | None:
    return game.score_reports.filter(status=ScoreReport.Status.PENDING).first()


def _check_score(game: Game, score_a: int, score_b: int) -> Team:
    league = game.schedule.league
    try:
        winner_index = validate_game_score(
            score_a, score_b, points_to_win=league.points_to_win, win_by=league.win_by
        )
    except InvalidScore as exc:
        raise ScoringError(str(exc)) from exc
    return game.team_a if winner_index == 0 else game.team_b


def _check_playable(game: Game) -> None:
    if game.schedule.status != Schedule.Status.PUBLISHED:
        raise ScoringError("Scores can only be entered once the schedule is published.")
    if game.status == Game.Status.CANCELLED:
        raise ScoringError("This game was cancelled.")


def has_started(game: Game) -> bool:
    return game.slot.starts_at <= timezone.now()


def _check_started(game: Game) -> None:
    """Players can't report a game before it starts (client rule).

    This stops a score landing on the wrong meeting when two teams play
    each other more than once. Organizers can still enter early results.
    """
    if not has_started(game):
        local = timezone.localtime(game.slot.starts_at, ZoneInfo(game.schedule.league.timezone))
        raise ScoringError(
            f"This game hasn't started yet. You can report the score from {local:%a %b} {local.day}, "
            f"{local:%I:%M %p}".replace(" 0", " ") + "."
        )


def _finalize(game: Game, score_a: int, score_b: int, winner: Team, source: str, status=Game.Status.FINAL):
    game.status = status
    game.score_a = score_a
    game.score_b = score_b
    game.winner = winner
    game.result_source = source
    game.save()


# --------------------------------------------------------------------------
# Player actions
# --------------------------------------------------------------------------


@transaction.atomic
def submit_score(game: Game, user, score_a: int, score_b: int) -> ScoreReport:
    """A player reports the final score of their own game.

    If the other team already reported the same score, the game is
    confirmed immediately. A different score replaces theirs (marked
    disputed) and now needs the other team's confirmation.
    """
    game = Game.objects.select_for_update().select_related("schedule__league", "slot").get(pk=game.pk)
    _check_playable(game)
    team = user_team_in_game(user, game)
    if team is None:
        raise ScoringError("Only players in this game can report its score.")
    _check_started(game)
    if game.status in (Game.Status.FINAL, Game.Status.FORFEIT):
        raise ScoringError("This game already has a final score. Ask the organizer to change it.")
    winner = _check_score(game, score_a, score_b)

    existing = pending_report(game)
    if existing:
        if existing.submitting_team_id == team.id:
            existing.status = ScoreReport.Status.SUPERSEDED
            existing.save(update_fields=["status"])
        elif (existing.score_a, existing.score_b) == (score_a, score_b):
            existing.status = ScoreReport.Status.CONFIRMED
            existing.responded_by = user
            existing.responded_at = timezone.now()
            existing.save(update_fields=["status", "responded_by", "responded_at"])
            _finalize(game, score_a, score_b, winner, Game.ResultSource.CONFIRMED)
            return existing
        else:
            existing.status = ScoreReport.Status.DISPUTED
            existing.responded_by = user
            existing.responded_at = timezone.now()
            existing.note = (existing.note or "Other team reported a different score.")[:200]
            existing.save(update_fields=["status", "responded_by", "responded_at", "note"])

    return ScoreReport.objects.create(
        game=game, submitted_by=user, submitting_team=team, score_a=score_a, score_b=score_b
    )


def _lock_report(report: ScoreReport) -> ScoreReport:
    """Lock the game, then read the report.

    Every scoring action locks the game first, so a confirmation and an
    organizer's change can't overwrite each other or deadlock.
    """
    game = Game.objects.select_for_update().select_related("schedule__league").get(pk=report.game_id)
    _check_playable(game)
    report = ScoreReport.objects.get(pk=report.pk)
    report.game = game
    return report


@transaction.atomic
def confirm_score(report: ScoreReport, user) -> Game:
    report = _lock_report(report)
    game = report.game
    if report.status != ScoreReport.Status.PENDING:
        raise ScoringError("This score is no longer waiting for confirmation.")
    team = user_team_in_game(user, game)
    if team is None or team.id == report.submitting_team_id:
        raise ScoringError("Only the other team can confirm this score.")
    winner = _check_score(game, report.score_a, report.score_b)
    report.status = ScoreReport.Status.CONFIRMED
    report.responded_by = user
    report.responded_at = timezone.now()
    report.save(update_fields=["status", "responded_by", "responded_at"])
    _finalize(game, report.score_a, report.score_b, winner, Game.ResultSource.CONFIRMED)
    return game


@transaction.atomic
def dispute_score(report: ScoreReport, user, note: str = "") -> ScoreReport:
    report = _lock_report(report)
    if report.status != ScoreReport.Status.PENDING:
        raise ScoringError("This score is no longer waiting for confirmation.")
    team = user_team_in_game(user, report.game)
    if team is None or team.id == report.submitting_team_id:
        raise ScoringError("Only the other team can dispute this score.")
    report.status = ScoreReport.Status.DISPUTED
    report.responded_by = user
    report.responded_at = timezone.now()
    report.note = note[:200]
    report.save(update_fields=["status", "responded_by", "responded_at", "note"])
    return report


# --------------------------------------------------------------------------
# Organizer actions
# --------------------------------------------------------------------------


def _require_organizer(game: Game, user) -> None:
    if not game.schedule.league.is_organizer(user):
        raise ScoringError("Only an organizer of this league can do that.")


def _close_pending(game: Game, user) -> None:
    game.score_reports.filter(status=ScoreReport.Status.PENDING).update(
        status=ScoreReport.Status.OVERRIDDEN, responded_by=user, responded_at=timezone.now()
    )


@transaction.atomic
def override_score(game: Game, user, score_a: int, score_b: int) -> Game:
    game = Game.objects.select_for_update().select_related("schedule__league").get(pk=game.pk)
    _require_organizer(game, user)
    _check_playable(game)
    winner = _check_score(game, score_a, score_b)
    _close_pending(game, user)
    ScoreReport.objects.create(
        game=game,
        submitted_by=user,
        submitting_team=None,
        score_a=score_a,
        score_b=score_b,
        status=ScoreReport.Status.OVERRIDDEN,
        responded_by=user,
        responded_at=timezone.now(),
        note="Set by organizer",
    )
    _finalize(game, score_a, score_b, winner, Game.ResultSource.OVERRIDE)
    return game


@transaction.atomic
def mark_forfeit(game: Game, user, forfeiting_team: Team) -> Game:
    game = Game.objects.select_for_update().select_related("schedule__league").get(pk=game.pk)
    _require_organizer(game, user)
    _check_playable(game)
    if forfeiting_team.id not in (game.team_a_id, game.team_b_id):
        raise ScoringError("That team isn't in this game.")
    league = game.schedule.league
    win, lose = league.forfeit_winner_score, league.forfeit_loser_score
    if forfeiting_team.id == game.team_a_id:
        score_a, score_b, winner = lose, win, game.team_b
    else:
        score_a, score_b, winner = win, lose, game.team_a
    _close_pending(game, user)
    _finalize(game, score_a, score_b, winner, Game.ResultSource.FORFEIT, status=Game.Status.FORFEIT)
    return game


@transaction.atomic
def cancel_game(game: Game, user) -> Game:
    game = Game.objects.select_for_update().select_related("schedule__league").get(pk=game.pk)
    _require_organizer(game, user)
    _close_pending(game, user)
    game.status = Game.Status.CANCELLED
    game.score_a = game.score_b = None
    game.winner = None
    game.result_source = ""
    game.save()
    return game


@transaction.atomic
def reset_game(game: Game, user) -> Game:
    """Undo a result, forfeit or cancellation; the game goes back to scheduled."""
    game = Game.objects.select_for_update().select_related("schedule__league").get(pk=game.pk)
    _require_organizer(game, user)
    _close_pending(game, user)
    # Settle old disputes too, or the game would return to the dispute list.
    # Who disputed it, and why, stays on the report.
    game.score_reports.filter(status=ScoreReport.Status.DISPUTED).update(status=ScoreReport.Status.OVERRIDDEN)
    game.status = Game.Status.SCHEDULED
    game.score_a = game.score_b = None
    game.winner = None
    game.result_source = ""
    game.save()
    return game


# --------------------------------------------------------------------------
# Standings
# --------------------------------------------------------------------------


def division_standings(division: Division, schedule: Schedule | None) -> list[StandingRow]:
    teams = list(division.teams.all())
    games = []
    if schedule is not None:
        games = [
            GameRecord(g.team_a_id, g.team_b_id, g.score_a, g.score_b)
            for g in schedule.games.filter(
                division=division, status__in=(Game.Status.FINAL, Game.Status.FORFEIT)
            ).only("team_a_id", "team_b_id", "score_a", "score_b")
        ]
    names = {t.id: t.name for t in teams}
    rows = compute_standings(names.keys(), games, division.league.tiebreakers, names)
    for row in rows:
        row.team = next(t for t in teams if t.id == row.team_id)
    return rows


def reports_awaiting(user) -> list[ScoreReport]:
    """Pending scores the user's team needs to confirm."""
    if not getattr(user, "is_authenticated", False):
        return []
    team_ids = list(TeamMembership.objects.filter(player__user=user).values_list("team_id", flat=True))
    return list(
        ScoreReport.objects.filter(status=ScoreReport.Status.PENDING)
        .filter(Q(game__team_a_id__in=team_ids) | Q(game__team_b_id__in=team_ids))
        .exclude(submitting_team_id__in=team_ids)
        .select_related("game__team_a", "game__team_b", "game__slot__night", "game__court", "game__schedule__league")
    )


def unconfirmed_reports(league: League):
    """Reported scores the other team hasn't answered, oldest first."""
    return (
        ScoreReport.objects.filter(
            game__schedule__league=league,
            game__schedule__status=Schedule.Status.PUBLISHED,
            status=ScoreReport.Status.PENDING,
        )
        .select_related("game__team_a", "game__team_b", "game__slot__night")
        .order_by("created_at")
    )


def disputed_games(league: League):
    return (
        Game.objects.filter(
            schedule__league=league,
            schedule__status=Schedule.Status.PUBLISHED,
            status=Game.Status.SCHEDULED,
            score_reports__status=ScoreReport.Status.DISPUTED,
        )
        .exclude(score_reports__status=ScoreReport.Status.PENDING)
        .distinct()
        .select_related("team_a", "team_b", "slot__night", "court")
    )
