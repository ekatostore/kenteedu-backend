"""The live connection: wss://<api>/ws/live/?ticket=… (tickets.py). The server sends
{"kind": "message", "conversation": id} or {"kind": "notification"}, and the browser
refetches through /api, so every rule about who sees what stays in the HTTP views.

The browser may send:
- {"type": "ping"} every 25 s: keeps the line open and the person "online" (C1);
- {"type": "typing", "conversation": id} while writing (C1): the others in that conversation
  get {"kind": "typing", "conversation": id, "person": {"id", "name"}}. Only to people in it,
  at most one every two seconds per conversation.
"""

import time
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from . import chat, push, tickets

TYPING_EVERY = 2.0  # seconds, per conversation
MEMBERS_FOR = 60.0  # seconds a membership check is trusted
SEEN_EVERY = 20.0


class LiveConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        query = parse_qs(self.scope.get("query_string", b"").decode())
        holder = await database_sync_to_async(tickets.redeem)(query.get("ticket", [""])[0])
        if holder is None:
            await self.close(code=4401)
            return
        self.holder = holder
        self.me = await database_sync_to_async(chat.whoami)(holder)
        self.typing_sent: dict[str, float] = {}
        self.members: dict[str, tuple[float, list[int] | None]] = {}
        self.last_seen = time.monotonic()
        self.live_group = push.group(holder.school, holder.account)
        await self.channel_layer.group_add(self.live_group, self.channel_name)
        await self.accept()
        await self.send_json({"kind": "hello"})

    async def disconnect(self, code):
        group = getattr(self, "live_group", None)
        if group:
            await self.channel_layer.group_discard(group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        kind = content.get("type")
        if kind == "ping":
            await self.send_json({"kind": "pong"})
            now = time.monotonic()
            if now - self.last_seen >= SEEN_EVERY:
                self.last_seen = now
                await database_sync_to_async(chat.seen)(self.holder)
        elif kind == "typing":
            await self.typing(content.get("conversation"))

    async def typing(self, conversation) -> None:
        if not isinstance(conversation, str) or len(conversation) > 40 or self.me is None:
            return
        now = time.monotonic()
        if now - self.typing_sent.get(conversation, 0.0) < TYPING_EVERY:
            return
        self.typing_sent[conversation] = now
        if len(self.typing_sent) > 200:  # forget old ones
            self.typing_sent = {conversation: now}
        checked, others = self.members.get(conversation, (0.0, None))
        if now - checked > MEMBERS_FOR:
            others = await database_sync_to_async(chat.typing_targets)(self.holder, conversation)
            self.members[conversation] = (now, others)
        if not others:
            return
        data = {"kind": "typing", "conversation": conversation, "person": self.me}
        for pk in others:
            await self.channel_layer.group_send(
                push.group(self.holder.school, pk), {"type": "live.event", "data": data}
            )

    async def live_event(self, event):
        await self.send_json(event["data"])
