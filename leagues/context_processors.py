from django.conf import settings


def site(request):
    return {"BOARD_POLL_SECONDS": settings.BOARD_POLL_SECONDS}
