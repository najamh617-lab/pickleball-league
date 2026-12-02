"""Guarantee that every user has a Player profile.

A signal is used (rather than creating the profile in the signup view) so
users created through the admin, `createsuperuser` or the seed command also
get one. Code elsewhere can then rely on `user.player` existing.
"""

from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Player


@receiver(post_save, sender=get_user_model(), dispatch_uid="accounts.create_player_profile")
def create_player_profile(sender, instance, created, raw=False, **kwargs):
    if raw or not created:
        return
    Player.objects.get_or_create(
        user=instance,
        defaults={"display_name": Player.default_display_name(instance)},
    )
