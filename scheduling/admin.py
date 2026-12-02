from django.contrib import admin

from .models import Bye, Game, Night, Schedule, TimeSlot


class NightInline(admin.TabularInline):
    model = Night
    extra = 0
    fields = ["date", "week_number", "status", "cancel_reason"]


@admin.register(Schedule)
class ScheduleAdmin(admin.ModelAdmin):
    list_display = ["league", "version", "status", "seed", "generated_at", "published_at"]
    list_filter = ["status", "league"]
    list_select_related = ["league"]
    readonly_fields = ["generated_at", "params_snapshot"]
    inlines = [NightInline]


class TimeSlotInline(admin.TabularInline):
    model = TimeSlot
    extra = 0


@admin.register(Night)
class NightAdmin(admin.ModelAdmin):
    list_display = ["date", "week_number", "status", "schedule"]
    list_filter = ["status", "schedule__league"]
    list_select_related = ["schedule__league"]
    inlines = [TimeSlotInline]


@admin.register(Game)
class GameAdmin(admin.ModelAdmin):
    list_display = [
        "__str__",
        "division",
        "slot",
        "court",
        "status",
        "score_a",
        "score_b",
        "winner",
        "is_makeup",
    ]
    list_filter = ["status", "division", "schedule__league", "slot__night__date"]
    search_fields = ["team_a__name", "team_b__name"]
    list_select_related = ["division", "slot__night", "court", "team_a", "team_b", "winner"]
    raw_id_fields = ["schedule", "slot", "original_slot", "team_a", "team_b"]
    # Results change only through scoring.services (organizer override,
    # forfeit, cancel, reset) so every change leaves a ScoreReport trail.
    readonly_fields = ["status", "score_a", "score_b", "winner", "result_source"]

    @admin.display(boolean=True, description="Make-up")
    def is_makeup(self, obj):
        return obj.is_makeup


@admin.register(Bye)
class ByeAdmin(admin.ModelAdmin):
    list_display = ["team", "division", "cycle", "round_number", "night"]
    list_filter = ["division"]
    list_select_related = ["team", "division", "night"]
