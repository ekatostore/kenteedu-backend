"""Telling open browsers that something changed: "a new message in conversation X", "you
have a new notification". The browser then refetches through /api as usual, so every rule
about who sees what stays in the HTTP views. Nothing is sent if no channel layer is set up,
and a failed push never fails the request (polling catches up)."""

import logging

from asgiref.sync import async_to_sync
from django.conf import settings

from apps.tenancy.context import on_commit

logger = logging.getLogger(__name__)


def group(school_pk: int, account_pk: int) -> str:
    return f"live.s{school_pk}.a{account_pk}"


def push(school, account_pks, data: dict) -> None:
    """After the current transaction commits, send `data` to each account's open tabs."""
    if school is None or not settings.LIVE_ENABLED:
        return
    school_pk = school.pk
    targets = sorted({pk for pk in account_pks if pk})
    if not targets:
        return

    def send() -> None:
        from channels.layers import get_channel_layer

        layer = get_channel_layer()
        if layer is None:
            return
        for pk in targets:
            try:
                async_to_sync(layer.group_send)(
                    group(school_pk, pk), {"type": "live.event", "data": data}
                )
            except Exception:  # Redis away: the browser's polling catches up
                logger.warning("Live push failed", exc_info=True)
                return

    on_commit(send)
