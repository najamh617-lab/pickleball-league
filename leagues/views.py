"""League pages: public browsing, player registration, organizer setup and teams."""

from __future__ import annotations

from datetime import time

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import FormView, ListView, TemplateView

from scheduling import services as scheduling_services
from scheduling.presenters import published_for, team_games
from scoring.services import division_standings, reports_awaiting

from . import services
from .forms import CourtsTimeForm, DivisionFormSet, FixForm, FormatForm, LeagueBasicsForm, RegisterForm, TeamForm
from .mixins import OrganizerRequiredMixin, PublicLeagueMixin
from .models import League, Registration, Team, TeamMembership

# ==========================================================================
# Public
# ==========================================================================


class HomeView(ListView):
    template_name = "leagues/home.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return League.objects.exclude(status=League.Status.DRAFT).annotate(team_count=Count("divisions__teams"))


class LeagueDetailView(PublicLeagueMixin, TemplateView):
    template_name = "leagues/league_detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        league = self.league
        schedule = published_for(league)
        player = getattr(self.request.user, "player", None)
        context.update(
            schedule=schedule,
            divisions=[
                {"division": d, "standings": division_standings(d, schedule)[:5]}
                for d in league.divisions.all()
            ],
            courts=league.courts.filter(is_active=True),
            registration_open=any(services.registration_is_open(d) for d in league.divisions.all()),
            my_team=services.player_team(player, league) if player else None,
            my_registration=services.active_registration(player, league) if player else None,
        )
        return context


class TeamDetailView(PublicLeagueMixin, TemplateView):
    template_name = "leagues/team_detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        team = get_object_or_404(Team.objects.select_related("division"), pk=self.kwargs["team_id"], league=self.league)
        schedule = published_for(self.league)
        rows = division_standings(team.division, schedule)
        context.update(
            team=team,
            members=team.memberships.select_related("player"),
            games=team_games(schedule, [team.id]) if schedule else [],
            byes=schedule.byes.filter(team=team).select_related("night") if schedule else [],
            standing=next((r for r in rows if r.team_id == team.id), None),
            is_member=team.memberships.filter(player__user_id=self.request.user.pk).exists(),
        )
        return context


# ==========================================================================
# Player
# ==========================================================================


class MeView(LoginRequiredMixin, TemplateView):
    template_name = "leagues/me.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        player = self.request.user.player
        memberships = TeamMembership.objects.filter(player=player).select_related("team__division__league")
        entries = []
        for m in memberships:
            league = m.team.league
            schedule = published_for(league)
            games = team_games(schedule, [m.team_id]) if schedule else []
            upcoming = [g for g in games if g.status == g.Status.SCHEDULED and g.slot.night.status == "scheduled"]
            entries.append(
                {
                    "league": league,
                    "team": m.team,
                    "teammates": [x.player for x in m.team.memberships.select_related("player") if x.player_id != player.id],
                    "needs_partner": m.team.memberships.count() < league.team_size,
                    "upcoming": upcoming[:3],
                    "byes": schedule.byes.filter(team=m.team).select_related("night") if schedule else [],
                }
            )
        solo = (
            Registration.objects.filter(player=player, looking_for_partner=True)
            .exclude(status=Registration.Status.WITHDRAWN)
            .select_related("league", "division")
        )
        context.update(
            entries=entries,
            solo_registrations=[r for r in solo if not services.player_team(player, r.league)],
            waitlisted=Registration.objects.filter(player=player, status=Registration.Status.WAITLISTED).select_related("league", "division"),
            awaiting=reports_awaiting(self.request.user),
            organizing=League.objects.filter(Q(owner=self.request.user) | Q(co_organizers=self.request.user)).distinct(),
        )
        return context


class RegisterView(LoginRequiredMixin, PublicLeagueMixin, FormView):
    template_name = "leagues/register.html"
    form_class = RegisterForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        player = self.request.user.player
        context["existing"] = services.active_registration(player, self.league)
        context["my_team"] = services.player_team(player, self.league)
        return context

    def form_valid(self, form):
        player = self.request.user.player
        division = form.cleaned_data["division"]
        try:
            if form.cleaned_data["mode"] == RegisterForm.MODE_SOLO:
                services.register_solo(player, division)
                messages.success(self.request, f"You're registered in {division.name}. The organizer will pair you with a partner.")
            else:
                team = services.register_with_new_team(player, division, form.cleaned_data["team_name"])
                if team is None:
                    messages.warning(
                        self.request, f"{division.name} is full, so you're on the waitlist. The organizer will be in touch."
                    )
                elif self.league.team_size > 1:
                    messages.success(self.request, f"{team.name} is registered. Send your partner the invite link below.")
                else:
                    messages.success(self.request, "You're registered.")
        except services.RegistrationError as exc:
            messages.error(self.request, str(exc))
            return redirect("league_register", slug=self.league.slug)
        return redirect("me")


class JoinTeamView(View):
    template_name = "leagues/join.html"

    def get_team(self):
        return get_object_or_404(Team.objects.select_related("division__league"), invite_token=self.kwargs["token"])

    def get(self, request, token):
        team = self.get_team()
        return render(request, self.template_name, {"team": team, "league": team.league, "members": team.memberships.select_related("player")})

    def post(self, request, token):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('signup')}?next={request.path}")
        team = self.get_team()
        try:
            services.join_team(request.user.player, team)
        except services.RegistrationError as exc:
            messages.error(request, str(exc))
            return redirect("join_team", token=token)
        messages.success(request, f"You joined {team.name}!")
        return redirect("me")


@login_required
@require_POST
def withdraw_view(request, slug):
    league = get_object_or_404(League, slug=slug)
    try:
        services.withdraw(request.user.player, league)
        messages.success(request, f"You've withdrawn from {league.name}.")
    except services.RegistrationError as exc:
        messages.error(request, str(exc))
    return redirect("me")


# ==========================================================================
# Organizer: setup wizard
# ==========================================================================

SETUP_STEPS = [
    ("basics", "Basics"),
    ("divisions", "Divisions"),
    ("courts", "Courts & time"),
    ("format", "Format"),
    ("review", "Check & open"),
]


class SetupStepMixin(OrganizerRequiredMixin):
    step = ""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["steps"] = SETUP_STEPS
        context["step"] = self.step
        context["locked"] = self.locked
        return context

    @property
    def locked(self) -> bool:
        return scheduling_services.published_schedule(self.league) is not None

    def next_step_url(self):
        names = [s for s, _ in SETUP_STEPS]
        index = names.index(self.step)
        return reverse(f"setup_{names[index + 1]}", kwargs={"slug": self.league.slug})


class LeagueCreateView(LoginRequiredMixin, FormView):
    template_name = "leagues/setup/basics.html"
    form_class = LeagueBasicsForm

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "steps": SETUP_STEPS, "step": "basics"}

    def form_valid(self, form):
        league = form.save(commit=False)
        league.owner = self.request.user
        league.slug = services.unique_slug(league.name)
        league.start_time = time(18, 0)
        league.end_time = time(21, 0)
        league.full_clean()
        league.save()
        messages.success(self.request, "League created. Now add divisions.")
        return redirect("setup_divisions", slug=league.slug)


class SetupBasicsView(SetupStepMixin, FormView):
    template_name = "leagues/setup/basics.html"
    form_class = LeagueBasicsForm
    step = "basics"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.league}

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.locked:
            # Time zone too: slot times are stored as instants, so changing
            # it would silently shift every published game time.
            for name in ("start_date", "num_weeks", "play_weekdays", "team_size", "timezone"):
                form.fields[name].disabled = True
        return form

    def form_valid(self, form):
        form.save()
        messages.success(self.request, "Saved.")
        return redirect(self.next_step_url())


class SetupDivisionsView(SetupStepMixin, TemplateView):
    template_name = "leagues/setup/divisions.html"
    step = "divisions"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault("formset", DivisionFormSet(instance=self.league))
        return context

    def post(self, request, *args, **kwargs):
        formset = DivisionFormSet(request.POST, instance=self.league)
        if formset.is_valid():
            for form in formset.deleted_forms:
                division = form.instance
                if division.pk and division.teams.exists():
                    messages.error(request, f"{division.name} has teams, so it can't be removed.")
                    return self.render_to_response(self.get_context_data(formset=formset))
            for i, form in enumerate(formset.ordered_forms if formset.can_order else formset.forms):
                form.instance.order = i
            formset.save()
            messages.success(request, "Divisions saved.")
            return redirect(self.next_step_url())
        return self.render_to_response(self.get_context_data(formset=formset))


class SetupCourtsView(SetupStepMixin, FormView):
    template_name = "leagues/setup/courts.html"
    form_class = CourtsTimeForm
    step = "courts"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.league}

    def get_initial(self):
        return {"court_count": self.league.courts.filter(is_active=True).count() or 4}

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.locked:
            for field in form.fields.values():
                field.disabled = True
        return form

    def form_valid(self, form):
        if self.locked:
            messages.error(self.request, "Courts and times are locked once the schedule is published.")
            return redirect(self.request.path)
        with transaction.atomic():
            form.save()
            scheduling_services.set_court_count(self.league, form.cleaned_data["court_count"])
        messages.success(self.request, "Saved.")
        return redirect(self.next_step_url())


class SetupFormatView(SetupStepMixin, FormView):
    template_name = "leagues/setup/format.html"
    form_class = FormatForm
    step = "format"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.league, "locked": self.locked}

    def form_valid(self, form):
        form.save()
        messages.success(self.request, "Saved.")
        return redirect(self.next_step_url())


class SetupReviewView(SetupStepMixin, TemplateView):
    template_name = "leagues/setup/review.html"
    step = "review"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        has_teams = Team.objects.filter(league=self.league).exists()
        report = scheduling_services.feasibility_for(self.league, actual=has_teams)
        context.update(
            report=report,
            using_actual=has_teams,
            fixes=scheduling_services.fix_options(self.league, report.fixes),
            courts=self.league.courts.filter(is_active=True).count(),
        )
        return context


@login_required
@require_POST
def apply_fix_view(request, slug):
    league = get_object_or_404(League, slug=slug)
    if not league.is_organizer(request.user):
        raise Http404
    if scheduling_services.published_schedule(league):
        messages.error(request, "The schedule is published; settings are locked.")
        return redirect("organizer_dashboard", slug=slug)
    form = FixForm(request.POST)
    if form.is_valid():
        try:
            scheduling_services.apply_fix(league, form.cleaned_data["kind"], form.cleaned_data["value"])
            messages.success(request, "Updated. Here's the new check.")
        except scheduling_services.SchedulingError as exc:
            messages.error(request, f"Couldn't apply that: {exc}")
        except ValidationError as exc:
            messages.error(request, "Couldn't apply that: " + " ".join(exc.messages))
    next_url = request.POST.get("next")
    if not next_url or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = reverse("setup_review", kwargs={"slug": slug})
    return redirect(next_url)


@login_required
@require_POST
def league_status_view(request, slug):
    """Open or close registration."""
    league = get_object_or_404(League, slug=slug)
    if not league.is_organizer(request.user):
        raise Http404
    action = request.POST.get("action")
    if action == "open" and league.status in (League.Status.DRAFT, League.Status.SCHEDULING):
        if not league.divisions.exists() or not league.courts.filter(is_active=True).exists():
            messages.error(request, "Add at least one division and one court first.")
        else:
            league.status = League.Status.REGISTRATION
            league.save(update_fields=["status", "updated_at"])
            league.divisions.update(registration_open=True)
            messages.success(request, "Registration is open. Share the league link with players.")
    elif action == "close" and league.status == League.Status.REGISTRATION:
        league.status = League.Status.SCHEDULING
        league.save(update_fields=["status", "updated_at"])
        league.divisions.update(registration_open=False)
        messages.success(request, "Registration closed. Next: build the schedule.")
    elif action == "complete" and league.status == League.Status.ACTIVE:
        league.status = League.Status.COMPLETE
        league.save(update_fields=["status", "updated_at"])
        messages.success(request, "League marked complete.")
    return redirect("organizer_dashboard", slug=slug)


# ==========================================================================
# Organizer: dashboard and teams
# ==========================================================================


class OrganizerHomeView(LoginRequiredMixin, ListView):
    template_name = "leagues/organizer_home.html"
    context_object_name = "leagues"

    def get_queryset(self):
        user = self.request.user
        return League.objects.filter(Q(owner=user) | Q(co_organizers=user)).distinct()


class OrganizerDashboardView(OrganizerRequiredMixin, TemplateView):
    template_name = "leagues/organizer_dashboard.html"

    def get_context_data(self, **kwargs):
        from scoring.services import disputed_games

        context = super().get_context_data(**kwargs)
        league = self.league
        teams = Team.objects.filter(league=league).annotate(size=Count("memberships"))
        context.update(
            divisions=league.divisions.annotate(team_count=Count("teams")),
            team_total=teams.count(),
            incomplete_teams=[t for t in teams if t.size < league.team_size],
            unpaired=services.unpaired_players(league),
            published=scheduling_services.published_schedule(league),
            draft=scheduling_services.latest_draft(league),
            disputes=disputed_games(league),
            courts=league.courts.filter(is_active=True).count(),
            public_url=self.request.build_absolute_uri(reverse("league_detail", kwargs={"slug": league.slug})),
        )
        return context


class TeamsManageView(OrganizerRequiredMixin, TemplateView):
    template_name = "leagues/organizer_teams.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            divisions=[
                {
                    "division": d,
                    "teams": d.teams.prefetch_related("memberships__player__user").annotate(size=Count("memberships")),
                }
                for d in self.league.divisions.all()
            ],
            unpaired=services.unpaired_players(self.league),
            waitlist=Registration.objects.filter(league=self.league, status=Registration.Status.WAITLISTED).select_related("player", "division"),
            form=context.get("form") or TeamForm(league=self.league),
        )
        return context

    def post(self, request, *args, **kwargs):
        form = TeamForm(request.POST, league=self.league)
        if form.is_valid():
            try:
                team = services.organizer_save_team(
                    form.cleaned_data["division"], form.cleaned_data["name"], form.cleaned_data["players"]
                )
                messages.success(request, f"Created {team.name}.")
                return redirect("organizer_teams", slug=self.league.slug)
            except services.RegistrationError as exc:
                form.add_error(None, str(exc))
        return self.render_to_response(self.get_context_data(form=form))


class TeamEditView(OrganizerRequiredMixin, TemplateView):
    template_name = "leagues/organizer_team_edit.html"

    def get_team(self):
        return get_object_or_404(Team, pk=self.kwargs["team_id"], league=self.league)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        team = self.get_team()
        context["team"] = team
        context["form"] = context.get("form") or TeamForm(
            league=self.league,
            team=team,
            initial={"name": team.name, "division": team.division, "players": [m.player for m in team.memberships.all()]},
        )
        context["invite_url"] = self.request.build_absolute_uri(reverse("join_team", kwargs={"token": team.invite_token}))
        return context

    def post(self, request, *args, **kwargs):
        team = self.get_team()
        if request.POST.get("action") == "delete":
            try:
                services.organizer_delete_team(team)
                messages.success(request, f"Deleted {team.name}.")
                return redirect("organizer_teams", slug=self.league.slug)
            except services.RegistrationError as exc:
                messages.error(request, str(exc))
                return redirect(request.path)
        form = TeamForm(request.POST, league=self.league, team=team)
        if form.is_valid():
            try:
                services.organizer_save_team(
                    form.cleaned_data["division"], form.cleaned_data["name"], form.cleaned_data["players"], team=team
                )
                messages.success(request, "Team saved.")
                return redirect("organizer_teams", slug=self.league.slug)
            except services.RegistrationError as exc:
                form.add_error(None, str(exc))
        return self.render_to_response(self.get_context_data(form=form))


@method_decorator(require_POST, name="dispatch")
class RegistrationActionView(OrganizerRequiredMixin, View):
    """Approve a waitlisted player or remove a registration."""

    def post(self, request, slug, registration_id):
        registration = get_object_or_404(Registration, pk=registration_id, league=self.league)
        action = request.POST.get("action")
        if action == "approve":
            registration.status = Registration.Status.APPROVED
            registration.looking_for_partner = True
            registration.save()
            messages.success(request, f"{registration.player} approved. Add them to a team below.")
        elif action == "remove":
            try:
                services.withdraw(registration.player, self.league)
                messages.success(request, f"Removed {registration.player}.")
            except services.RegistrationError as exc:
                messages.error(request, str(exc))
        return redirect("organizer_teams", slug=slug)
