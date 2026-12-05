"""Schedule pages: public schedule and live board, player schedule, organizer tools."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.utils.cache import patch_cache_control
from django.views.generic import TemplateView

from leagues.mixins import OrganizerRequiredMixin, PublicLeagueMixin
from leagues.models import Court, Team, TeamMembership
from scoring import services as scoring_services

from . import services
from .models import Game, Night, Schedule, TimeSlot
from .presenters import featured_night, games_with_pending, night_grids, published_for, team_games

# ==========================================================================
# Public
# ==========================================================================


class PublicScheduleView(PublicLeagueMixin, TemplateView):
    template_name = "scheduling/schedule.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        schedule = published_for(self.league)
        context["schedule"] = schedule
        if not schedule:
            return context
        division_id = self.request.GET.get("division") or ""
        team_id = self.request.GET.get("team") or ""
        week = self.request.GET.get("week") or ""

        games = Game.objects.filter(schedule=schedule)
        if division_id.isdigit():
            games = games.filter(division_id=int(division_id))
        if team_id.isdigit():
            games = games.filter(Q(team_a_id=int(team_id)) | Q(team_b_id=int(team_id)))
        nights = schedule.nights.all()
        if week.isdigit():
            nights = nights.filter(week_number=int(week))
            games = games.filter(slot__night__in=nights)
        games = games_with_pending(games.order_by("slot__night__date", "slot__index", "court__order"))

        by_night = {n.id: {"night": n, "games": []} for n in nights}
        for game in games:
            if game.slot.night_id in by_night:
                by_night[game.slot.night_id]["games"].append(game)
        context.update(
            nights=[v for v in by_night.values() if v["games"] or v["night"].status == Night.Status.CANCELLED],
            divisions=self.league.divisions.all(),
            teams=Team.objects.filter(league=self.league).order_by("name"),
            weeks=sorted(set(schedule.nights.values_list("week_number", flat=True))),
            selected={"division": division_id, "team": team_id, "week": week},
        )
        return context


class TonightView(PublicLeagueMixin, TemplateView):
    """Spectator board. The board partial is polled by HTMX."""

    template_name = "scheduling/tonight.html"
    partial = False

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        # The board changes every few seconds; never serve a cached copy.
        patch_cache_control(response, no_cache=True, max_age=0, must_revalidate=True)
        return response

    def get_template_names(self):
        return ["scheduling/_board.html"] if self.partial else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        schedule = published_for(self.league)
        context["schedule"] = schedule
        if schedule:
            night, label = featured_night(schedule)
            context["night_label"] = label
            context["grid"] = night_grids(schedule, [night])[0] if night else None
            context["poll"] = label == "Tonight"
        return context


# ==========================================================================
# Player
# ==========================================================================


class MyScheduleView(LoginRequiredMixin, TemplateView):
    template_name = "scheduling/my_schedule.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        memberships = TeamMembership.objects.filter(player__user=self.request.user).select_related("team__division__league")
        sections = []
        for m in memberships:
            schedule = published_for(m.team.league)
            sections.append(
                {
                    "league": m.team.league,
                    "team": m.team,
                    "games": team_games(schedule, [m.team_id]) if schedule else [],
                    "byes": schedule.byes.filter(team=m.team).select_related("night") if schedule else [],
                    "published": schedule is not None,
                }
            )
        context["sections"] = sections
        return context


# ==========================================================================
# Organizer
# ==========================================================================


class OrganizerScheduleView(OrganizerRequiredMixin, TemplateView):
    template_name = "scheduling/organizer_schedule.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        league = self.league
        report = services.feasibility_for(league, actual=True)
        draft = services.latest_draft(league)
        published = services.published_schedule(league)
        showing = draft or published
        context.update(
            report=report,
            fixes=services.fix_options(league, report.fixes),
            draft=draft,
            published=published,
            showing=showing,
            grids=night_grids(showing) if showing else [],
            locked=services.schedule_has_results(published),
            draft_changes=services.schedule_changes(draft) if draft else [],
            published_changes=services.schedule_changes(published) if published and not draft else [],
            incomplete_teams=[t for t in Team.objects.filter(league=league) if t.memberships.count() < league.team_size],
        )
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        try:
            if action == "generate":
                schedule = services.generate_schedule(self.league)
                messages.success(request, f"Draft v{schedule.version} ready. Review it, swap games if needed, then publish.")
            elif action == "publish":
                draft = get_object_or_404(Schedule, pk=request.POST.get("schedule"), league=self.league)
                services.publish_schedule(draft)
                messages.success(request, "Schedule published. Players and spectators can see it now.")
            elif action == "discard":
                Schedule.objects.filter(league=self.league, status=Schedule.Status.DRAFT).delete()
                messages.success(request, "Draft discarded.")
        except services.SchedulingError as exc:
            messages.error(request, str(exc))
        return redirect("organizer_schedule", slug=self.league.slug)


class OrganizerGameView(OrganizerRequiredMixin, TemplateView):
    template_name = "scheduling/organizer_game.html"

    def get_game(self) -> Game:
        return get_object_or_404(
            Game.objects.select_related("team_a", "team_b", "slot__night", "court", "division", "schedule"),
            pk=self.kwargs["game_id"],
            schedule__league=self.league,
        )

    def get_context_data(self, **kwargs):
        from scoring.forms import ScoreForm

        context = super().get_context_data(**kwargs)
        game = self.get_game()
        editable = game.status == Game.Status.SCHEDULED and not game.score_reports.exists()
        swap_options = []
        open_cells = []
        if editable:
            swap_options = list(
                Game.objects.filter(schedule=game.schedule, status=Game.Status.SCHEDULED, score_reports__isnull=True)
                .exclude(pk=game.pk)
                .select_related("team_a", "team_b", "slot__night", "court")
                .order_by("slot__night__date", "slot__index", "court__order")
            )
            open_cells = services.open_cells(game.schedule)
        # Start from the reported score, so settling it is one tap.
        result = game if game.score_a is not None else scoring_services.pending_report(game) or game
        context.update(
            game=game,
            editable=editable,
            swap_options=swap_options,
            open_cells=open_cells,
            reports=game.score_reports.select_related("submitted_by", "submitting_team"),
            score_form=ScoreForm(game=game, initial={"score_a": result.score_a, "score_b": result.score_b}),
            published=game.schedule.status == Schedule.Status.PUBLISHED,
        )
        return context

    def post(self, request, *args, **kwargs):
        game = self.get_game()
        action = request.POST.get("action")
        try:
            if action == "swap":
                other = get_object_or_404(Game, pk=request.POST.get("other"), schedule=game.schedule)
                services.swap_games(game, other)
                messages.success(request, "Games swapped.")
            elif action == "move":
                slot_id, _, court_id = (request.POST.get("cell") or "").partition(":")
                slot = get_object_or_404(TimeSlot, pk=slot_id, night__schedule=game.schedule)
                court = get_object_or_404(Court, pk=court_id, league=self.league)
                services.move_game(game, slot, court)
                messages.success(request, "Game moved.")
            elif action == "score":
                score_a, score_b = int(request.POST["score_a"]), int(request.POST["score_b"])
                scoring_services.override_score(game, request.user, score_a, score_b)
                messages.success(request, "Score saved.")
            elif action == "forfeit":
                team = get_object_or_404(Team, pk=request.POST.get("team"))
                scoring_services.mark_forfeit(game, request.user, team)
                messages.success(request, f"Recorded a forfeit by {team.name}.")
            elif action == "cancel":
                scoring_services.cancel_game(game, request.user)
                messages.success(request, "Game cancelled. It won't count in the standings.")
            elif action == "reset":
                scoring_services.reset_game(game, request.user)
                messages.success(request, "Game reset to scheduled.")
        except (services.SchedulingError, scoring_services.ScoringError) as exc:
            messages.error(request, str(exc))
        except (KeyError, ValueError):
            messages.error(request, "Enter both scores as whole numbers.")
        return redirect("organizer_game", slug=self.league.slug, game_id=game.pk)


class NightsView(OrganizerRequiredMixin, TemplateView):
    template_name = "scheduling/organizer_nights.html"

    def get_context_data(self, **kwargs):
        from leagues.forms import RainoutForm

        context = super().get_context_data(**kwargs)
        schedule = services.published_schedule(self.league)
        nights = []
        if schedule:
            for night in schedule.nights.all():
                games = Game.objects.filter(slot__night=night)
                nights.append(
                    {
                        "night": night,
                        "games": games.count(),
                        "unplayed": games.filter(status=Game.Status.SCHEDULED).count(),
                        "moved_in": games.filter(original_slot__isnull=False).count(),
                    }
                )
        night_id, _, extra = (self.request.GET.get("suggest") or "").partition(":")
        if night_id.isdigit() and extra.isdigit():
            context.update(suggest_night=int(night_id), suggest_extra=int(extra))
        context.update(schedule=schedule, nights=nights, form=RainoutForm())
        return context

    def post(self, request, *args, **kwargs):
        schedule = services.published_schedule(self.league)
        night = get_object_or_404(Night, pk=request.POST.get("night"), schedule=schedule)
        try:
            extra = int(request.POST.get("extra_slots") or 0)
        except ValueError:
            extra = 0
        try:
            plan = services.cancel_night(night, reason=request.POST.get("reason", ""), extra_slots=max(0, min(extra, 6)))
            messages.success(request, f"{night} cancelled. {len(plan.moves)} game(s) moved to make-up spots.")
        except services.SchedulingError as exc:
            messages.error(request, str(exc))
            needed = services.extra_slots_needed(night)
            if needed:
                return redirect(f"{request.path}?suggest={night.pk}:{needed}")
        return redirect("organizer_nights", slug=self.league.slug)
