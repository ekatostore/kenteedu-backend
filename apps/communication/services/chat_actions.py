"""What you can do to a message or a conversation (C1): edit (15 minutes), delete for everyone
(24 hours; a group's admins any time), react, pin, forward, report to the office, search,
mute and archive.

Edits and deletes keep the original in the audit log, for safeguarding: the school can see
what was said even after it's changed or removed.
"""

from django.db.models import Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.tenancy.context import atomic

from .. import rules
from ..models import (
    ChatMessage,
    Conversation,
    MessageReaction,
    MessageReport,
    Participant,
)
from . import chat

SEARCH_LIMIT = 50


def find(conversation: Conversation, message_id) -> ChatMessage:
    found = (
        ChatMessage.objects.select_related("sender__user", "attachment")
        .defer("attachment__content", "attachment__thumbnail")
        .filter(conversation=conversation, public_id=message_id)
        .first()
    )
    if found is None:
        raise NotFoundError("That message isn’t in this conversation.")
    return found


def _is_group_admin(account, conversation) -> bool:
    return (
        conversation.kind == Conversation.Kind.GROUP
        and Participant.objects.filter(
            conversation=conversation, account=account, is_admin=True, left_at__isnull=True
        ).exists()
    )


def _changed(school, conversation) -> None:
    if school is not None:
        chat._live(school, conversation, {"kind": "changed"})


# --- edit and delete ----------------------------------------------------------------------------


def edit(account, conversation, message: ChatMessage, text: str, *, school=None, request=None):
    text = text.strip()
    if not rules.may_edit(
        mine=message.sender_id == account.pk,
        sent_at=message.created_at,
        now=timezone.now(),
        deleted=message.deleted_at is not None,
        system=message.is_system,
    ):
        raise Conflict(
            "Messages can be edited for 15 minutes after they’re sent.", code="edit_closed"
        )
    if not text and message.attachment_id is None:
        raise ApiError("Write a message.", code="invalid")
    if text == message.body:
        return message
    before = message.body
    with atomic():
        message.body = text[:4000]
        message.edited_at = timezone.now()
        message.link_preview = None
        message.save(update_fields=["body", "edited_at", "link_preview", "updated_at"])
        record_event(
            "communication.message_edited",
            actor=account.user,
            target=message,
            summary=f"Edited a message in {_where(conversation)}",
            request=request,
            metadata={
                "conversation": str(conversation.public_id),
                "before": before,
                "after": message.body,
            },
        )
        _changed(school, conversation)
        if school is not None:
            chat._queue_link_preview(school, message)
    return message


def delete(
    account, conversation, message: ChatMessage, *, school=None, request=None, by_office=False
):
    """Delete for everyone: "This message was deleted" stays in its place."""
    allowed = by_office or rules.may_delete(
        mine=message.sender_id == account.pk,
        group_admin=_is_group_admin(account, conversation),
        sent_at=message.created_at,
        now=timezone.now(),
        deleted=message.deleted_at is not None,
        system=message.is_system,
    )
    if not allowed:
        raise Conflict(
            "Messages can be deleted for everyone for 24 hours after they’re sent.",
            code="delete_closed",
        )
    if message.deleted_at is not None:
        return message
    attachment = message.attachment
    with atomic():
        record_event(
            "communication.message_deleted",
            actor=account.user,
            target=message,
            summary=f"Deleted a message in {_where(conversation)}",
            request=request,
            metadata={
                "conversation": str(conversation.public_id),
                "sender": message.sender.user.full_name if message.sender_id else "",
                "body": message.body,
                "attachment": (
                    {
                        "id": str(attachment.public_id),
                        "filename": attachment.filename,
                        "content_type": attachment.content_type,
                    }
                    if attachment
                    else None
                ),
                "by_office": by_office,
            },
        )
        message.body = ""
        message.attachment = None
        message.link_preview = None
        message.deleted_at = timezone.now()
        message.deleted_by = account
        message.save(
            update_fields=[
                "body",
                "attachment",
                "link_preview",
                "deleted_at",
                "deleted_by",
                "updated_at",
            ]
        )
        MessageReaction.objects.filter(message=message).delete()
        if conversation.pinned_message_id == message.pk:
            Conversation.objects.filter(pk=conversation.pk).update(pinned_message=None)
        _changed(school, conversation)
    return message


def _where(conversation) -> str:
    if conversation.kind == Conversation.Kind.GROUP:
        return f"the group “{conversation.name}”"
    return "a direct conversation"


# --- reactions ----------------------------------------------------------------------------------


def react(account, conversation, message: ChatMessage, emoji: str, *, school=None) -> str | None:
    """Your reaction to a message: the same emoji again takes it off; another changes it."""
    if emoji not in rules.REACTIONS:
        raise ApiError("Choose one of the reactions.", code="invalid")
    if message.deleted_at is not None or message.is_system:
        raise Conflict("You can’t react to that message.", code="not_allowed")
    with atomic():
        found = MessageReaction.objects.filter(message=message, account=account).first()
        if found is not None and found.emoji == emoji:
            found.delete()
            result = None
        elif found is not None:
            found.emoji = emoji
            found.save(update_fields=["emoji", "updated_at"])
            result = emoji
        else:
            MessageReaction.objects.create(message=message, account=account, emoji=emoji)
            result = emoji
        _changed(school, conversation)
    return result


def reactions_data(message: ChatMessage, me) -> list[dict]:
    """[{"emoji", "count", "mine", "people"}] in the picker's order."""
    found: dict[str, dict] = {}
    for reaction in message.reactions.all():
        item = found.setdefault(
            reaction.emoji, {"emoji": reaction.emoji, "count": 0, "mine": False, "people": []}
        )
        item["count"] += 1
        item["mine"] = item["mine"] or reaction.account_id == me.pk
        if len(item["people"]) < 10:
            item["people"].append(reaction.account.user.full_name)
    order = {e: i for i, e in enumerate(rules.REACTIONS)}
    return sorted(found.values(), key=lambda r: order.get(r["emoji"], 99))


# --- pin ----------------------------------------------------------------------------------------


def pin(account, conversation, message: ChatMessage | None, *, school=None) -> None:
    """One pinned message per conversation: a group's admins pin, or either person in a direct
    conversation."""
    if conversation.kind == Conversation.Kind.GROUP and not _is_group_admin(account, conversation):
        raise ApiError(
            "Only the group’s admins can pin messages.", code="permission_denied", status=403
        )
    if message is not None and (message.deleted_at is not None or message.is_system):
        raise Conflict("That message can’t be pinned.", code="not_allowed")
    with atomic():
        conversation.pinned_message = message
        conversation.save(update_fields=["pinned_message", "updated_at"])
        who = account.user.full_name
        chat.system(
            conversation, f"{who} pinned a message" if message else f"{who} unpinned the message"
        )
        _changed(school, conversation)


# --- forward ------------------------------------------------------------------------------------


def forward(account, message: ChatMessage, targets: list[Conversation], *, school=None) -> int:
    """Send a copy of a message (its file too) to up to five of your conversations."""
    if message.deleted_at is not None or message.is_system:
        raise Conflict("That message can’t be forwarded.", code="not_allowed")
    if not targets or len(targets) > rules.FORWARD_MAX:
        raise ApiError("Choose up to five conversations.", code="invalid")
    sent = 0
    for target in targets:
        member = Participant.objects.filter(
            conversation=target, account=account, left_at__isnull=True
        ).first()
        if member is None:
            raise NotFoundError("We couldn’t find that conversation.")
        if not chat.can_post(account, target, is_admin=member.is_admin):
            raise Conflict(
                f"You can’t post in {target.name or 'that conversation'}.", code="admins_only"
            )
    for target in targets:
        chat.post(
            account,
            target,
            message.body,
            attachment=message.attachment,
            school=school,
            forwarded=True,
        )
        sent += 1
    return sent


# --- reports ------------------------------------------------------------------------------------


def report(account, conversation, message: ChatMessage, *, reason: str, note: str, school=None):
    if message.is_system or message.deleted_at is not None:
        raise Conflict("That message can’t be reported.", code="not_allowed")
    if message.sender_id == account.pk:
        raise Conflict("You can’t report your own message.", code="not_allowed")
    if MessageReport.objects.filter(
        message=message, reported_by=account, status=MessageReport.Status.OPEN
    ).exists():
        raise Conflict("You’ve already reported this message.", code="already_reported")
    with atomic():
        found = MessageReport.objects.create(
            message=message,
            conversation=conversation,
            reported_by=account,
            reason=reason,
            note=note.strip()[:500],
            body=message.body,
            sender_name=message.sender.user.full_name if message.sender_id else "",
        )
        if school is not None:
            _tell_the_office(school, account, found)
    return found


def reviewers():
    from . import notify as notifier

    return notifier.staff_with("messages", "delete", whole_school=True)


def _tell_the_office(school, account, found: MessageReport) -> None:
    from apps.notifications.events import MESSAGE_REPORTED

    from . import notify as notifier

    notifier.notify(
        school,
        MESSAGE_REPORTED,
        accounts=reviewers(),
        title=f"{account.user.full_name} reported a message",
        body=f"{found.get_reason_display()}: “{rules.snippet(found.body, 100)}”",
        link=f"/messages/reports/{found.public_id}",
        action_label="Review",
        dedupe=f"report:{found.public_id}",
        email=(
            "A chat message was reported",
            f"{account.user.full_name} reported a message from {found.sender_name} "
            f"({found.get_reason_display()}). Review it in Messages → Reports.",
        ),
    )


def context(found: MessageReport, around: int = 5) -> list[ChatMessage]:
    """The reported message with a few either side, for the person reviewing it."""
    if found.message_id is None or found.conversation_id is None:
        return []
    message = found.message
    queryset = (
        ChatMessage.objects.filter(conversation_id=found.conversation_id)
        .select_related("sender__user", "attachment")
        .defer("attachment__content", "attachment__thumbnail")
    )
    older = queryset.filter(
        Q(created_at__lt=message.created_at) | Q(created_at=message.created_at, id__lt=message.id)
    ).order_by("-created_at", "-id")[:around]
    newer = queryset.filter(
        Q(created_at__gt=message.created_at) | Q(created_at=message.created_at, id__gt=message.id)
    )[:around]
    return [*reversed(list(older)), message, *newer]


def review(
    account, found: MessageReport, *, action: str, note: str = "", school=None, request=None
):
    """dismiss (no action needed) or remove (delete the message for everyone)."""
    if found.status != MessageReport.Status.OPEN:
        raise Conflict("That report has already been reviewed.", code="already_reviewed")
    with atomic():
        if action == "remove" and found.message_id is not None:
            message = ChatMessage.objects.select_related("sender__user", "attachment").get(
                pk=found.message_id
            )
            conversation = Conversation.objects.get(pk=message.conversation_id)
            if message.deleted_at is None:
                delete(
                    account, conversation, message, school=school, request=request, by_office=True
                )
            chat.system(conversation, "A message was removed by the school")
        found.status = (
            MessageReport.Status.REMOVED if action == "remove" else MessageReport.Status.DISMISSED
        )
        found.reviewed_by = account
        found.reviewed_at = timezone.now()
        found.review_note = note.strip()[:500]
        found.save(
            update_fields=["status", "reviewed_by", "reviewed_at", "review_note", "updated_at"]
        )
        record_event(
            "communication.message_report_reviewed",
            actor=account.user,
            target=found,
            summary=f"Message report: {found.get_status_display()}",
            request=request,
            metadata={"reason": found.reason, "action": action, "body": found.body},
        )
    return found


# --- search -------------------------------------------------------------------------------------


def search_in(conversation, q: str) -> list[ChatMessage]:
    text = q.strip()
    if len(text) < 2:
        return []
    return list(
        ChatMessage.objects.filter(
            conversation=conversation,
            is_system=False,
            deleted_at__isnull=True,
            body__icontains=text,
        )
        .select_related("sender__user")
        .order_by("-created_at", "-id")[:SEARCH_LIMIT]
    )


def search_all(account, q: str) -> list[ChatMessage]:
    """Messages in all your conversations (not requests waiting for you, nor left ones)."""
    text = q.strip()
    if len(text) < 2:
        return []
    mine = Participant.objects.filter(account=account, left_at__isnull=True).values("conversation")
    waiting = Q(
        conversation__status__in=[Conversation.Status.REQUEST, Conversation.Status.DECLINED]
    ) & ~Q(conversation__requested_by=account)
    return list(
        ChatMessage.objects.filter(
            conversation__in=mine, is_system=False, deleted_at__isnull=True, body__icontains=text
        )
        .exclude(waiting)
        .select_related("sender__user", "conversation")
        .order_by("-created_at", "-id")[:30]
    )


# --- mute and archive ---------------------------------------------------------------------------


def set_mute(participant: Participant, choice: str | None) -> None:
    """8h, week or always; None unmutes."""
    if choice is None:
        participant.muted_until = None
    elif choice in rules.MUTE_FOR:
        participant.muted_until = timezone.now() + rules.MUTE_FOR[choice]
    else:
        raise ApiError("Choose how long to mute it for.", code="invalid")
    participant.save(update_fields=["muted_until", "updated_at"])


def set_archived(participant: Participant, archived: bool) -> None:
    participant.archived_at = timezone.now() if archived else None
    participant.save(update_fields=["archived_at", "updated_at"])
