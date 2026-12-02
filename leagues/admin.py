"""Django admin for staff/superusers.

Organizers use the app's own pages under /organize/; the admin is the
back-office tool for the site operator, so it isn't scoped per organizer.
"""

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.forms.models import BaseInlineFormSet

from .models import Court, Division, League, Registration, Team, TeamMembership


class CourtInline(admin.TabularInline):
    model = Court
    extra = 0


class DivisionInline(admin.TabularInline):
    model = Division
    extra = 0
    fields = ["name", "order", "expected_teams", "max_teams", "registration_open"]


@admin.register(League)
class LeagueAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "status",
        "start_date",
        "num_weeks",
        "play_nights_display",
        "slots_per_night",
        "matchups_per_pair",
        "owner",
    ]
    list_filter = ["status", "team_size"]
    search_fields = ["name", "slug", "owner__username"]
    prepopulated_fields = {"slug": ["name"]}
    filter_horizontal = ["co_organizers"]
    raw_id_fields = ["owner"]
    inlines = [DivisionInline, CourtInline]
    fieldsets = [
        (None, {"fields": ["name", "slug", "status", "owner", "co_organizers", "timezone"]}),
        (
            "Time frame",
            {
                "fields": [
                    "start_date",
                    "num_weeks",
                    "play_weekdays",
                    "start_time",
                    "end_time",
                    "slot_minutes",
                    "changeover_minutes",
                    "max_games_per_night",
                ]
            },
        ),
        (
            "Format and scoring",
            {
                "fields": [
                    "matchups_per_pair",
                    "team_size",
                    "points_to_win",
                    "win_by",
                    "forfeit_winner_score",
                    "forfeit_loser_score",
                    "tiebreakers",
                ]
            },
        ),
    ]


@admin.register(Division)
class DivisionAdmin(admin.ModelAdmin):
    list_display = ["name", "league", "order", "expected_teams", "max_teams", "registration_open"]
    list_filter = ["league", "registration_open"]
    list_select_related = ["league"]


@admin.register(Registration)
class RegistrationAdmin(admin.ModelAdmin):
    list_display = ["player", "division", "league", "status", "looking_for_partner", "created_at"]
    list_filter = ["status", "looking_for_partner", "league"]
    search_fields = ["player__display_name", "player__user__email"]
    list_select_related = ["player", "division", "league"]
    raw_id_fields = ["player"]
    actions = ["approve"]

    @admin.action(description="Approve selected registrations")
    def approve(self, request, queryset):
        updated = queryset.exclude(status=Registration.Status.WITHDRAWN).update(
            status=Registration.Status.APPROVED
        )
        self.message_user(request, f"Approved {updated} registration(s).")


class TeamMembershipFormSet(BaseInlineFormSet):
    """Checks the roster as a whole.

    Each membership row only sees players already saved, so two new rows
    added together could overfill a team or list the same player twice.
    """

    def clean(self):
        super().clean()
        team = self.instance
        if any(self.errors) or not team.division_id:
            return
        players = [
            form.cleaned_data["player"]
            for form in self.forms
            if form.cleaned_data.get("player") and not form.cleaned_data.get("DELETE")
        ]
        if len({p.pk for p in players}) != len(players):
            raise ValidationError("A player can only be listed once.")
        limit = team.division.league.team_size
        if len(players) > limit:
            raise ValidationError(f"A team in this league can have at most {limit} player(s).")


class TeamMembershipInline(admin.TabularInline):
    model = TeamMembership
    formset = TeamMembershipFormSet
    extra = 0
    raw_id_fields = ["player"]


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ["name", "division", "league", "captain", "created_at"]
    list_filter = ["league", "division"]
    search_fields = ["name", "memberships__player__display_name"]
    list_select_related = ["division", "league", "captain"]
    raw_id_fields = ["captain"]
    readonly_fields = ["invite_token"]
    inlines = [TeamMembershipInline]
