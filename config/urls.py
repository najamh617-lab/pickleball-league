"""Root URL configuration.

Public (no login):   /, /l/<slug>/..., /games/<id>/, /join/<token>/
Players (login):     /me/, /me/schedule/, /l/<slug>/register/, score actions
Organizers (login + per-league permission): /organize/...
"""

from django.contrib import admin
from django.urls import include, path

from leagues import views as league_views
from scheduling import views as schedule_views
from scoring import views as score_views

admin.site.site_header = "Pickleball League Admin"
admin.site.site_title = "Pickleball League Admin"

public = [
    path("", league_views.HomeView.as_view(), name="home"),
    path("l/<slug:slug>/", league_views.LeagueDetailView.as_view(), name="league_detail"),
    path("l/<slug:slug>/tonight/", schedule_views.TonightView.as_view(), name="tonight"),
    path("l/<slug:slug>/tonight/board/", schedule_views.TonightView.as_view(partial=True), name="tonight_board"),
    path("l/<slug:slug>/schedule/", schedule_views.PublicScheduleView.as_view(), name="public_schedule"),
    path("l/<slug:slug>/standings/", score_views.StandingsView.as_view(), name="standings"),
    path("l/<slug:slug>/teams/<int:team_id>/", league_views.TeamDetailView.as_view(), name="team_detail"),
    path("games/<int:game_id>/", score_views.game_detail, name="game_detail"),
    path("join/<str:token>/", league_views.JoinTeamView.as_view(), name="join_team"),
]

player = [
    path("me/", league_views.MeView.as_view(), name="me"),
    path("me/schedule/", schedule_views.MyScheduleView.as_view(), name="my_schedule"),
    path("l/<slug:slug>/register/", league_views.RegisterView.as_view(), name="league_register"),
    path("l/<slug:slug>/withdraw/", league_views.withdraw_view, name="league_withdraw"),
    path("games/<int:game_id>/score/", score_views.submit_score_view, name="submit_score"),
    path("scores/<int:report_id>/confirm/", score_views.confirm_score_view, name="confirm_score"),
    path("scores/<int:report_id>/dispute/", score_views.dispute_score_view, name="dispute_score"),
]

organizer = [
    path("organize/", league_views.OrganizerHomeView.as_view(), name="organizer_home"),
    path("organize/new/", league_views.LeagueCreateView.as_view(), name="league_create"),
    path("organize/<slug:slug>/", league_views.OrganizerDashboardView.as_view(), name="organizer_dashboard"),
    path("organize/<slug:slug>/setup/basics/", league_views.SetupBasicsView.as_view(), name="setup_basics"),
    path("organize/<slug:slug>/setup/divisions/", league_views.SetupDivisionsView.as_view(), name="setup_divisions"),
    path("organize/<slug:slug>/setup/courts/", league_views.SetupCourtsView.as_view(), name="setup_courts"),
    path("organize/<slug:slug>/setup/format/", league_views.SetupFormatView.as_view(), name="setup_format"),
    path("organize/<slug:slug>/setup/review/", league_views.SetupReviewView.as_view(), name="setup_review"),
    path("organize/<slug:slug>/fix/", league_views.apply_fix_view, name="apply_fix"),
    path("organize/<slug:slug>/status/", league_views.league_status_view, name="league_status"),
    path("organize/<slug:slug>/teams/", league_views.TeamsManageView.as_view(), name="organizer_teams"),
    path("organize/<slug:slug>/teams/<int:team_id>/", league_views.TeamEditView.as_view(), name="organizer_team_edit"),
    path(
        "organize/<slug:slug>/registrations/<int:registration_id>/",
        league_views.RegistrationActionView.as_view(),
        name="registration_action",
    ),
    path("organize/<slug:slug>/schedule/", schedule_views.OrganizerScheduleView.as_view(), name="organizer_schedule"),
    path("organize/<slug:slug>/games/<int:game_id>/", schedule_views.OrganizerGameView.as_view(), name="organizer_game"),
    path("organize/<slug:slug>/nights/", schedule_views.NightsView.as_view(), name="organizer_nights"),
]

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    *public,
    *player,
    *organizer,
]
