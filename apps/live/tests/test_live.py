"""Live updates: tickets (one school, one person, one use, one minute) and the pushes a new
chat message and a notification send to open browsers."""

import asyncio

import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core import signing
from django.test import TestCase

from apps.communication.services import chat
from apps.live import push, tickets
from apps.live.tickets import SALT
from apps.tenancy.middleware import resolve

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def _listen(school, account) -> str:
    layer = get_channel_layer()
    channel = async_to_sync(layer.new_channel)()
    async_to_sync(layer.group_add)(push.group(school.pk, account.pk), channel)
    return channel


def _drain(channel) -> list[dict]:
    """Everything sent to the channel so far (waits a moment for each)."""

    async def go():
        layer, found = get_channel_layer(), []
        while True:
            try:
                found.append((await asyncio.wait_for(layer.receive(channel), 0.2))["data"])
            except TimeoutError:
                return found

    return async_to_sync(go)()


def test_tickets(school, member, sign_in):
    admin = member("school_admin")
    client = sign_in(admin)
    answer = client.get("/api/v1/live/ticket/").json()
    assert answer["url"].startswith("ws") and "?ticket=" in answer["url"]
    ticket = answer["url"].split("?ticket=")[1]
    holder = tickets.redeem(ticket)
    assert holder == tickets.Holder(school.pk, admin.pk)
    assert tickets.redeem(ticket) is None  # once only
    forged = signing.dumps({"s": school.pk, "a": admin.pk, "v": 1, "n": "x"}, salt="other")
    assert tickets.redeem(forged) is None
    # A password change (new credentials version) stops older tickets.
    stale = signing.dumps(
        {"s": school.pk, "a": admin.pk, "v": admin.credentials_version + 1, "n": "y"}, salt=SALT
    )
    assert tickets.redeem(stale) is None


def test_a_new_message_reaches_open_browsers(school, member):
    route = resolve(school.slug)
    alice, kofi = member("school_admin", name="Alice Owusu"), member("teacher", name="Kofi Asare")
    conversation = chat.start_direct(alice, kofi, text="")
    kofi_tab = _listen(school, kofi)
    with TestCase.captureOnCommitCallbacks(using=ALIAS, execute=True):
        chat.post(alice, conversation, "Staff meeting at 3", school=route)
    events = _drain(kofi_tab)
    message = next(e for e in events if e["kind"] == "message")
    assert message["conversation"] == str(conversation.public_id)


def test_the_redis_layer_waits_longer_than_channels_redis_blocks(settings, monkeypatch):
    """Live connections dropped every ~5 s on redis-py 8: its default read timeout (5 s)
    equals channels_redis's BZPOPMIN wait (5 s). The settings give the layer a longer one."""
    import importlib

    from channels_redis.core import RedisChannelLayer

    import config.settings.base as base

    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    try:
        reloaded = importlib.reload(base)
        host = reloaded.CHANNEL_LAYERS["default"]["CONFIG"]["hosts"][0]
        assert host["socket_timeout"] > RedisChannelLayer.brpop_timeout
        layer = RedisChannelLayer(**reloaded.CHANNEL_LAYERS["default"]["CONFIG"])
        pool = layer.create_pool(0)
        assert pool.connection_kwargs["socket_timeout"] > RedisChannelLayer.brpop_timeout
    finally:
        monkeypatch.delenv("REDIS_URL", raising=False)
        importlib.reload(base)
