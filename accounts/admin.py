from django.contrib import admin

from .models import Player


@admin.register(Player)
class PlayerAdmin(admin.ModelAdmin):
    list_display = ["display_name", "user", "phone", "created_at"]
    search_fields = ["display_name", "user__username", "user__email", "phone"]
    list_select_related = ["user"]
    raw_id_fields = ["user"]
