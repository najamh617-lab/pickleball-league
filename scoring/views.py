"""Game detail with score entry, and standings."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from leagues.mixins import PublicLeagueMixin
from scheduling.models import Game, Schedule
from scheduling.presenters import published_for

from . import services
from .forms import DisputeForm, ScoreForm
from .models import ScoreReport
from .tiebreakers import SHORT_LABELS, TIEBREAKER_LABELS


def _load_game(request, game_id) -> Game:
    game = get_object_or_404(
        Game.objects.select_related(
            "team_a", "team_b", "winner", "court", "division", "slot__night", "schedule__league", "original_slot__night"
        ),
        pk=game_id,
    )
    league = game.schedule.league
    if game.schedule.status != Schedule.Status.PUBLISHED and not league.is_organizer(request.user):
        raise PermissionDenied
    return game


def game_detail(request, game_id):
    game = _load_game(request, game_id)
    league = game.schedule.league
    timezone.activate(ZoneInfo(league.timezone))
    try:
        my_team = services.user_team_in_game(request.user, game)
        pending = game.pending = services.pending_report(game)  # `game.pending` drives the status badge
        own_pending = bool(pending and my_team and pending.submitting_team_id == my_team.id)
        can_submit = (
            my_team is not None
            and game.status == Game.Status.SCHEDULED
            and game.schedule.status == Schedule.Status.PUBLISHED
            and services.has_started(game)
        )
        can_confirm = bool(pending and my_team and not own_pending)
        return render(
            request,
            "scoring/game_detail.html",
            {
                "game": game,
                "league": league,
                "my_team": my_team,
                "pending": pending,
                "can_submit": can_submit,
                "can_confirm": can_confirm,
                "own_pending": own_pending,
                "not_started": my_team is not None and not services.has_started(game),
                "score_form": ScoreForm(
                    game=game,
                    initial={"score_a": pending.score_a, "score_b": pending.score_b} if own_pending else None,
                ),
                "dispute_form": DisputeForm(),
                "is_organizer": league.is_organizer(request.user),
                "history": game.score_reports.exclude(status=ScoreReport.Status.PENDING).select_related("submitting_team")[:5],
            },
        )
    finally:
        timezone.deactivate()


@login_required
@require_POST
def submit_score_view(request, game_id):
    game = _load_game(request, game_id)
    form = ScoreForm(request.POST, game=game)
    if not form.is_valid():
        messages.error(request, "Enter both scores as whole numbers.")
        return redirect("game_detail", game_id=game.pk)
    try:
        report = services.submit_score(game, request.user, form.cleaned_data["score_a"], form.cleaned_data["score_b"])
        if report.status == ScoreReport.Status.CONFIRMED:
            messages.success(request, "Both teams agree, so the score is final.")
        else:
            messages.success(request, "Score sent. It's pending until the other team confirms it.")
    except services.ScoringError as exc:
        messages.error(request, str(exc))
    return redirect("game_detail", game_id=game.pk)


@login_required
@require_POST
def confirm_score_view(request, report_id):
    report = get_object_or_404(ScoreReport, pk=report_id)
    try:
        services.confirm_score(report, request.user)
        messages.success(request, "Score confirmed. Standings are updated.")
    except services.ScoringError as exc:
        messages.error(request, str(exc))
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure()):
        return redirect(next_url)
    return redirect("game_detail", game_id=report.game_id)


@login_required
@require_POST
def dispute_score_view(request, report_id):
    report = get_object_or_404(ScoreReport, pk=report_id)
    form = DisputeForm(request.POST)
    note = form.cleaned_data["note"] if form.is_valid() else ""
    try:
        services.dispute_score(report, request.user, note)
        messages.success(request, "Disputed. Enter the score you think is right, or the organizer will settle it.")
    except services.ScoringError as exc:
        messages.error(request, str(exc))
    return redirect("game_detail", game_id=report.game_id)


class StandingsView(PublicLeagueMixin, TemplateView):
    template_name = "scoring/standings.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        schedule = published_for(self.league)
        context["tables"] = [
            {"division": d, "rows": services.division_standings(d, schedule)} for d in self.league.divisions.all()
        ]
        context["rules"] = [TIEBREAKER_LABELS[r] for r in self.league.tiebreakers]
        context["rule_labels"] = SHORT_LABELS
        return context
