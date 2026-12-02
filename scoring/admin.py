from django.contrib import admin

from .models import ScoreReport


@admin.register(ScoreReport)
class ScoreReportAdmin(admin.ModelAdmin):
    list_display = ["game", "score_a", "score_b", "status", "submitting_team", "submitted_by", "created_at"]
    list_filter = ["status"]
    search_fields = ["game__team_a__name", "game__team_b__name", "submitted_by__username"]
    list_select_related = ["game__team_a", "game__team_b", "submitting_team", "submitted_by"]
    raw_id_fields = ["game", "submitted_by", "responded_by", "submitting_team"]

    # The report history is an audit trail: viewable here, written only by
    # scoring.services through the app's score pages.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
