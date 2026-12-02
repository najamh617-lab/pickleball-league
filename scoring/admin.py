from django.contrib import admin

from .models import ScoreReport


@admin.register(ScoreReport)
class ScoreReportAdmin(admin.ModelAdmin):
    list_display = ["game", "score_a", "score_b", "status", "submitting_team", "submitted_by", "created_at"]
    list_filter = ["status"]
    search_fields = ["game__team_a__name", "game__team_b__name", "submitted_by__username"]
    list_select_related = ["game__team_a", "game__team_b", "submitting_team", "submitted_by"]
    raw_id_fields = ["game", "submitted_by", "responded_by", "submitting_team"]
