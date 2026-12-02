"""View mixins that load a league by slug, set its time zone and enforce roles.

Permissions are always checked on the server; templates only hide buttons
as a convenience.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import League


class LeagueTimezoneMixin:
    """Render all datetimes in the league's own time zone."""

    league: League

    def dispatch(self, request, *args, **kwargs):
        self.league = self.get_league()
        timezone.activate(ZoneInfo(self.league.timezone))
        try:
            response = super().dispatch(request, *args, **kwargs)
            # TemplateResponses render lazily; render now, while the zone is active.
            if hasattr(response, "render") and not getattr(response, "is_rendered", True):
                response.render()
            return response
        finally:
            timezone.deactivate()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["league"] = self.league
        context["is_organizer"] = self.league.is_organizer(self.request.user)
        return context


class PublicLeagueMixin(LeagueTimezoneMixin):
    """Anyone can view a league once it's out of draft. Organizers can always view."""

    def get_league(self) -> League:
        league = get_object_or_404(League, slug=self.kwargs["slug"])
        if league.status == League.Status.DRAFT and not league.is_organizer(self.request.user):
            raise PermissionDenied
        return league


class OrganizerRequiredMixin(LoginRequiredMixin, LeagueTimezoneMixin):
    """Only the league's owner and co-organizers get through."""

    def get_league(self) -> League:
        league = get_object_or_404(League, slug=self.kwargs["slug"])
        if not league.is_organizer(self.request.user):
            raise PermissionDenied("You're not an organizer of this league.")
        return league
