from zoneinfo import ZoneInfo

from django import template
from django.utils import timezone

register = template.Library()


@register.filter
def in_tz(value, tzname):
    """Convert an aware datetime into a league's wall-clock time.

    Returns a naive datetime so the `date` filter doesn't convert it again
    into whatever time zone happens to be active.
    """
    if not value or not tzname:
        return value
    return timezone.localtime(value, ZoneInfo(tzname)).replace(tzinfo=None)


@register.filter
def get_item(mapping, key):
    return mapping.get(key) if hasattr(mapping, "get") else None


@register.filter
def pct(value):
    return f"{value:.3f}".lstrip("0") if value < 1 else "1.000"
