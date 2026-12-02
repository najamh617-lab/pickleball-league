from django.conf import settings
from django.db import models


class Player(models.Model):
    """A person who plays in leagues.

    Every player has a login (client decision), so this is a required
    one-to-one profile on the auth user. It holds league-facing details
    (display name, phone) and keeps the auth model untouched.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="player",
    )
    display_name = models.CharField(max_length=80)
    phone = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["display_name"]

    def __str__(self) -> str:
        return self.display_name

    @staticmethod
    def default_display_name(user) -> str:
        full_name = user.get_full_name().strip()
        return full_name or user.get_username()
