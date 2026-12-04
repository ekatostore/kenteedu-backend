"""Messages & chat (screens 07/04, 07/05): direct messages and group chats between staff,
parents and students, with unread counts. Who may message whom:

- Staff: anyone at the school.
- Parents: staff who teach or lead one of their children's classes, and the office (staff
  with a whole-school scope). Never other parents.
- Students: their own teachers.

The app checks for new messages by asking for those after the last one it has (polling),
or as soon as the live connection says so (apps/live).

C1 made it behave like the chat apps people know: message requests (a family's first message
to a member of staff waits until accepted), delivered and read ticks, replies, mentions,
mute and archive, quiet hours. Editing, deleting, reactions, pins, forwarding, reports and
search are in chat_actions.py; privacy, presence and quiet hours in chat_people.py.
"""

import uuid

from django.db.models import Exists, F, Max, OuterRef, Q, Subquery
from django.utils import timezone

from apps.academics.models import ClassSubject, Department, SchoolClass
from apps.access.models import SchoolAccount
from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.people.models import Guardian, Student, StudentGuardian
from apps.tenancy.context import atomic

from .. import rules
from ..models import ChatMessage, ChatSettings, Conversation, Participant
from . import chat_people, common

PAGE = 50


def kind_of(account: SchoolAccount) -> str:
    return account.role.kind


def _children(account) -> list[Student]:
    return list(
        Student.objects.filter(
            guardian_links__guardian__account=account, status=Student.Status.ACTIVE
        ).distinct()
    )


def _teacher_accounts_for(students) -> set[int]:
    """Accounts of staff who lead or teach the students' current classes."""
    from apps.academics.services.years import current_year

    year = current_year()
    classes = SchoolClass.objects.filter(
        enrollments__student__in=students, enrollments__year=year
    ).distinct()
    leads = set(classes.exclude(class_teacher=None).values_list("class_teacher_id", flat=True))
    teaches = set(
        ClassSubject.objects.filter(
            school_class__in=classes, teacher__account__isnull=False
        ).values_list("teacher__account_id", flat=True)
    )
    return leads | teaches


def contactable(account):
    """Everyone this person may start a conversation with."""
    accounts = (
        SchoolAccount.objects.select_related("user", "role")
        .filter(status=SchoolAccount.Status.ACTIVE, role__kind__in=("staff", "parent", "student"))
        .exclude(pk=account.pk)
    )
    kind = kind_of(account)
    if kind == "staff":
        return accounts
    if kind == "parent":
        teachers = _teacher_accounts_for(_children(account))
        return accounts.filter(role__kind="staff").filter(
            Q(pk__in=teachers) | Q(role__data_scope="all")
        )
    student = Student.objects.filter(account=account).first()
    teachers = _teacher_accounts_for([student]) if student else set()
    return accounts.filter(pk__in=teachers)


def describe(account: SchoolAccount) -> str:
    """ "Parent of Efua (JHS 2B) and Kofi (P4A)", "Teacher · Mathematics"."""
    if account.role.kind == "parent":
        from apps.academics.services.years import current_year

        year = current_year()
        children = []
        for link in StudentGuardian.objects.select_related("student").filter(
            guardian__account=account, student__status=Student.Status.ACTIVE
        ):
            enrollment = (
                link.student.enrollments.select_related("school_class__level")
                .filter(year=year)
                .first()
            )
            where = f" ({enrollment.school_class.name})" if enrollment else ""
            children.append(f"{link.student.first_name}{where}")
        if not children:
            return "Parent"
        joined = (
            children[0]
            if len(children) == 1
            else (", ".join(children[:-1]) + " and " + children[-1])
        )
        return f"Parent of {joined}"
    staff = getattr(account, "staff", None)
    if staff is not None and staff.position:
        return f"{account.role.name} · {staff.position}"
    return account.display_title or account.role.name


# --- conversations ------------------------------------------------------------------------------


def _check_contacts(account, others: list[SchoolAccount]) -> None:
    allowed = set(contactable(account).values_list("pk", flat=True))
    blocked = [o for o in others if o.pk not in allowed]
    if blocked:
        raise ApiError(
            f"You can’t message {blocked[0].user.full_name} here.",
            code="not_contactable",
            status=403,
        )


def start_direct(account, other: SchoolAccount, *, text: str = "") -> Conversation:
    """The conversation between the two of you (one per pair). A parent's or student's first
    message to a member of staff starts as a request; staff starting it, or replying, accepts
    it."""
    if other.pk == account.pk:
        raise ApiError("Choose someone else to message.", code="invalid")
    _check_contacts(account, [other])
    key = rules.pair_key(account.pk, other.pk)
    with atomic():
        conversation = Conversation.objects.filter(
            kind=Conversation.Kind.DIRECT, pair_key=key
        ).first()
        if conversation is None:
            request = rules.needs_request(kind_of(account), kind_of(other))
            conversation = Conversation.objects.create(
                kind=Conversation.Kind.DIRECT,
                pair_key=key,
                created_by=account,
                status=Conversation.Status.REQUEST if request else Conversation.Status.ACCEPTED,
                requested_by=account if request else None,
            )
            Participant.objects.bulk_create(
                [Participant(conversation=conversation, account=a) for a in (account, other)]
            )
        else:
            Participant.objects.filter(conversation=conversation).update(left_at=None)
            if conversation.status != Conversation.Status.ACCEPTED:
                if conversation.requested_by_id == account.pk:
                    if conversation.status == Conversation.Status.DECLINED:
                        raise Conflict(
                            f"{other.user.full_name} didn’t accept your message request. "
                            "You can message the school office instead.",
                            code="request_declined",
                        )
                else:
                    _accept(conversation)
        if text.strip():
            post(account, conversation, text)
    return conversation


def _accept(conversation: Conversation) -> None:
    conversation.status = Conversation.Status.ACCEPTED
    conversation.save(update_fields=["status", "updated_at"])


def answer_request(account, conversation: Conversation, *, accept: bool, school=None) -> None:
    """The member of staff accepts or declines a family's message request."""
    if (
        conversation.status == Conversation.Status.ACCEPTED
        or conversation.requested_by_id == account.pk
    ):
        raise Conflict("That isn’t a message request for you.", code="not_a_request")
    with atomic():
        conversation.status = (
            Conversation.Status.ACCEPTED if accept else Conversation.Status.DECLINED
        )
        conversation.save(update_fields=["status", "updated_at"])
        if school is not None:
            _live(school, conversation, {"kind": "changed"})


def start_group(
    account, *, name: str, members: list[SchoolAccount], text: str = "", admins_only: bool = False
) -> Conversation:
    if kind_of(account) != "staff":
        raise ApiError("Group chats are started by staff.", code="permission_denied", status=403)
    members = [m for m in {m.pk: m for m in members}.values() if m.pk != account.pk]
    if not members:
        raise ApiError(
            "Add at least one person.",
            code="invalid",
            extra={"members": ["Add at least one person."]},
        )
    if len(members) > 500:
        raise ApiError("Groups can have up to 500 people.", code="invalid")
    _check_contacts(account, members)
    if not name.strip():
        raise ApiError(
            "Give the group a name.", code="invalid", extra={"name": ["Give the group a name."]}
        )
    with atomic():
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            name=name.strip()[:80],
            admins_only=admins_only,
            created_by=account,
        )
        Participant.objects.create(conversation=conversation, account=account, is_admin=True)
        Participant.objects.bulk_create(
            [Participant(conversation=conversation, account=m) for m in members]
        )
        system(conversation, f"{account.user.full_name} created the group")
        if text.strip():
            post(account, conversation, text)
    return conversation


def quick_groups(account) -> list[dict]:
    """ "Quick add": a level's teachers, a class's parents (with portal accounts), heads of
    department."""
    if kind_of(account) != "staff":
        return []
    groups = []
    for level_name, class_ids in _levels():
        teachers = set(
            SchoolClass.objects.filter(pk__in=class_ids)
            .exclude(class_teacher=None)
            .values_list("class_teacher_id", flat=True)
        )
        teachers |= set(
            ClassSubject.objects.filter(
                school_class_id__in=class_ids, teacher__account__isnull=False
            ).values_list("teacher__account_id", flat=True)
        )
        if teachers:
            groups.append(
                {
                    "key": f"teachers:{level_name}",
                    "label": f"All {level_name} teachers",
                    "accounts": sorted(teachers),
                }
            )
    classes = (
        common.own_classes(account)
        if not common.whole_school(account)
        else SchoolClass.objects.all()
    )
    for school_class in classes.select_related("level"):
        parents = set(
            Guardian.objects.filter(
                child_links__student__enrollments__school_class=school_class,
                child_links__student__status=Student.Status.ACTIVE,
                account__status="active",
            ).values_list("account_id", flat=True)
        )
        if parents:
            groups.append(
                {
                    "key": f"parents:{school_class.public_id}",
                    "label": f"{school_class.name} parents",
                    "accounts": sorted(parents),
                }
            )
    heads = set(Department.objects.exclude(head=None).values_list("head_id", flat=True))
    if heads:
        groups.append({"key": "heads", "label": "Heads of department", "accounts": sorted(heads)})
    allowed = set(contactable(account).values_list("pk", flat=True))
    for group in groups:
        group["accounts"] = [a for a in group["accounts"] if a in allowed]
    return [g for g in groups if g["accounts"]]


def _levels():
    from apps.academics.models import GradeLevel

    for level in GradeLevel.objects.order_by("position"):
        ids = list(level.classes.values_list("pk", flat=True))
        if ids:
            yield level.name, ids


def mine(account, *, tab: str = "all", q: str = ""):
    """The conversation list, newest first, with each one's unread count and last message.
    Tabs: all, parents, staff, groups, unread, archived and requests (families' first
    messages waiting for this member of staff)."""
    membership = Participant.objects.filter(conversation=OuterRef("pk"), account=account)
    last = ChatMessage.objects.filter(conversation=OuterRef("pk")).order_by("-created_at", "-id")
    queryset = (
        Conversation.objects.filter(
            participants__account=account, participants__left_at__isnull=True
        )
        .annotate(
            my_last_read=Subquery(membership.values("last_read_at")[:1]),
            my_muted_until=Subquery(membership.values("muted_until")[:1]),
            my_archived_at=Subquery(membership.values("archived_at")[:1]),
            last_body=Subquery(last.values("body")[:1]),
            last_sender=Subquery(last.values("sender_id")[:1]),
            last_deleted=Subquery(last.values("deleted_at")[:1]),
            last_type=Subquery(last.values("attachment__content_type")[:1]),
            last_system=Subquery(last.values("is_system")[:1]),
        )
        .filter(Q(last_message_at__isnull=False) | Q(kind=Conversation.Kind.GROUP))
    )
    waiting_for_me = Q(status__in=[Conversation.Status.REQUEST, Conversation.Status.DECLINED]) & ~Q(
        requested_by=account
    )
    if tab == "requests":
        return (
            queryset.filter(status=Conversation.Status.REQUEST)
            .exclude(requested_by=account)
            .order_by(F("last_message_at").desc(nulls_last=True), "-created_at")
        )
    queryset = queryset.exclude(waiting_for_me)
    if tab == "archived":
        queryset = queryset.filter(my_archived_at__isnull=False)
    else:
        queryset = queryset.filter(my_archived_at__isnull=True)
    if tab == "groups":
        queryset = queryset.filter(kind=Conversation.Kind.GROUP)
    elif tab in ("parents", "staff"):
        kind = "parent" if tab == "parents" else "staff"
        others = (
            Participant.objects.filter(account__role__kind=kind)
            .exclude(account=account)
            .values("conversation")
        )
        queryset = queryset.filter(kind=Conversation.Kind.DIRECT, pk__in=others)
    elif tab == "unread":
        newer = ChatMessage.objects.filter(
            conversation=OuterRef("pk"), is_system=False, deleted_at__isnull=True
        ).exclude(sender=account)
        queryset = queryset.filter(
            Exists(newer.filter(created_at__gt=OuterRef("my_last_read")))
            | (Q(my_last_read__isnull=True) & Exists(newer))
        )
    if q.strip():
        text = q.strip()
        queryset = queryset.filter(
            Q(name__icontains=text)
            | Q(participants__account__user__full_name__icontains=text)
            | Q(messages__body__icontains=text, messages__deleted_at__isnull=True)
        ).distinct()
    return queryset.order_by(F("last_message_at").desc(nulls_last=True), "-created_at")


def _unread(account, conversation, last_read):
    queryset = ChatMessage.objects.filter(
        conversation=conversation, is_system=False, deleted_at__isnull=True
    ).exclude(sender=account)
    if last_read is not None:
        queryset = queryset.filter(created_at__gt=last_read)
    return queryset


def unread_count(account, conversation, last_read) -> int:
    return _unread(account, conversation, last_read).count()


def is_muted(muted_until, *, now=None) -> bool:
    return muted_until is not None and muted_until > (now or timezone.now())


def total_unread(account) -> int:
    """The Messages badge: unread messages, leaving out muted conversations and requests
    waiting for this person (counted apart in request_count)."""
    total = 0
    now = timezone.now()
    for item in (
        Participant.objects.filter(account=account, left_at__isnull=True)
        .select_related("conversation")
        .exclude(conversation__status=Conversation.Status.DECLINED)
    ):
        conversation = item.conversation
        if (
            conversation.status == Conversation.Status.REQUEST
            and conversation.requested_by_id != account.pk
        ):
            continue
        if is_muted(item.muted_until, now=now):
            continue
        total += unread_count(account, conversation, item.last_read_at)
    return total


def request_count(account) -> int:
    return (
        Participant.objects.filter(
            account=account,
            left_at__isnull=True,
            conversation__status=Conversation.Status.REQUEST,
        )
        .exclude(conversation__requested_by=account)
        .count()
    )


def membership(account, conversation_id) -> tuple[Conversation, Participant]:
    found = (
        Participant.objects.select_related("conversation")
        .filter(conversation__public_id=conversation_id, account=account, left_at__isnull=True)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that conversation.")
    return found.conversation, found


def _page_queryset(conversation: Conversation):
    return (
        ChatMessage.objects.filter(conversation=conversation)
        .select_related(
            "sender__user",
            "sender__role",
            "attachment",
            "reply_to__sender__user",
            "reply_to__attachment",
        )
        .prefetch_related("reactions__account__user")
        .defer("attachment__content", "attachment__thumbnail")
    )


def messages(
    conversation: Conversation, *, before=None, after=None, around=None
) -> list[ChatMessage]:
    """A page of messages (oldest first). after: new ones since the last you have (polling).
    around: a search result with the messages either side of it."""
    queryset = _page_queryset(conversation)
    if after is not None:
        return list(
            queryset.filter(
                Q(created_at__gt=after.created_at) | Q(created_at=after.created_at, id__gt=after.id)
            )[:PAGE]
        )
    if around is not None:
        older = queryset.filter(
            Q(created_at__lt=around.created_at) | Q(created_at=around.created_at, id__lte=around.id)
        ).order_by("-created_at", "-id")[: PAGE // 2]
        newer = queryset.filter(
            Q(created_at__gt=around.created_at) | Q(created_at=around.created_at, id__gt=around.id)
        )[: PAGE // 2]
        return [*reversed(list(older)), *newer]
    if before is not None:
        queryset = queryset.filter(
            Q(created_at__lt=before.created_at) | Q(created_at=before.created_at, id__lt=before.id)
        )
    return list(reversed(list(queryset.order_by("-created_at", "-id")[:PAGE])))


def receipts_for(account, conversation: Conversation, page: list[ChatMessage]) -> dict:
    """Ticks for my messages on the page: message pk → {"state", "read", "of"}. If I keep my
    read receipts to myself, I see nobody's (delivered at most)."""
    mine_on_page = [m for m in page if m.sender_id == account.pk and not m.is_system]
    if not mine_on_page:
        return {}
    others = list(
        Participant.objects.filter(conversation=conversation, left_at__isnull=True)
        .exclude(account=account)
        .values_list("account_id", "delivered_at", "last_read_at")
    )
    prefs = chat_people.preferences_for([account.pk, *[o[0] for o in others]])
    i_share = prefs[account.pk].read_receipts
    hidden = conversation.status != Conversation.Status.ACCEPTED  # a request: no read ticks
    rows = [
        (delivered, read, i_share and not hidden and prefs[pk].read_receipts)
        for pk, delivered, read in others
    ]
    return {m.pk: rules.receipt(m.created_at, rows) for m in mine_on_page}


def can_post(account, conversation: Conversation, *, is_admin: bool) -> bool:
    if conversation.admins_only and not is_admin:
        return False
    if conversation.status == Conversation.Status.DECLINED:
        return conversation.requested_by_id != account.pk
    return True


def post(
    account,
    conversation: Conversation,
    text: str,
    *,
    attachment=None,
    school=None,
    reply_to: ChatMessage | None = None,
    mentions: list[SchoolAccount] | None = None,
    client_id=None,
    forwarded: bool = False,
) -> ChatMessage:
    if client_id is not None:
        # The app sends again when it didn't hear back: the first one counts.
        sent = ChatMessage.objects.filter(sender=account, client_id=client_id).first()
        if sent is not None:
            if sent.conversation_id != conversation.pk:
                raise Conflict("That message id is already used.", code="duplicate")
            return sent
    if not text.strip() and attachment is None:
        raise ApiError("Write a message.", code="invalid")
    if not forwarded:
        common.own_attachment(attachment, account)
    me = Participant.objects.filter(
        conversation=conversation, account=account, left_at__isnull=True
    ).first()
    if conversation.admins_only and (me is None or not me.is_admin):
        raise Conflict("Only the group’s admins can post here.", code="admins_only")
    if (
        conversation.status == Conversation.Status.DECLINED
        and conversation.requested_by_id == account.pk
    ):
        raise Conflict(
            "Your message request wasn’t accepted. You can message the school office instead.",
            code="request_declined",
        )
    if reply_to is not None and reply_to.conversation_id != conversation.pk:
        raise ApiError("Reply to a message in this conversation.", code="invalid")
    mentioned = _mentions(conversation, account, mentions or [])
    now = timezone.now()
    with atomic():
        if (
            conversation.status != Conversation.Status.ACCEPTED
            and conversation.requested_by_id != account.pk
        ):
            _accept(conversation)  # the member of staff replied
        message = ChatMessage.objects.create(
            conversation=conversation,
            sender=account,
            body=text.strip()[:4000],
            attachment=attachment,
            reply_to=reply_to,
            mentions=[str(a.public_id) for a in mentioned],
            client_id=client_id,
            forwarded=forwarded,
        )
        Conversation.objects.filter(pk=conversation.pk).update(last_message_at=message.created_at)
        Participant.objects.filter(conversation=conversation, account=account).update(
            last_read_at=message.created_at, delivered_at=message.created_at, archived_at=None
        )
        _bell_read(account, conversation, now)  # writing in it means you've seen it
        # An archived conversation comes back with a new message, unless it's muted.
        Participant.objects.filter(
            conversation=conversation, archived_at__isnull=False, left_at__isnull=True
        ).exclude(account=account).filter(
            Q(muted_until__isnull=True) | Q(muted_until__lt=now)
        ).update(archived_at=None)
        if school is not None:
            _notify(school, account, conversation, message, mentioned=mentioned)
            _live(school, conversation)
            _queue_link_preview(school, message)
    return message


def _bell_read(account, conversation, now) -> None:
    from apps.notifications.events import NEW_MESSAGE
    from apps.notifications.models import Notification

    Notification.objects.filter(
        recipient=account.user,
        event=NEW_MESSAGE,
        read_at__isnull=True,
        link=f"/messages/{conversation.public_id}",
    ).update(read_at=now, updated_at=now)


def _mentions(conversation, account, people: list[SchoolAccount]) -> list[SchoolAccount]:
    """Only people in the conversation can be mentioned (not yourself)."""
    if not people:
        return []
    ids = set(
        Participant.objects.filter(
            conversation=conversation, left_at__isnull=True, account__in=people
        ).values_list("account_id", flat=True)
    )
    return [p for p in {p.pk: p for p in people}.values() if p.pk in ids and p.pk != account.pk]


def _queue_link_preview(school, message: ChatMessage) -> None:
    from apps.tenancy.context import on_commit

    from ..tasks import fetch_link_preview

    if not rules.first_link(message.body) or not ChatSettings.current().link_previews:
        return
    on_commit(lambda: fetch_link_preview.delay(school.pk, message.pk))


def _live(school, conversation, data: dict | None = None, *, accounts=None) -> None:
    """Open browsers of everyone in the conversation (the sender's other tabs too), or of the
    accounts given."""
    from apps.live.push import push

    if accounts is None:
        accounts = Participant.objects.filter(
            conversation=conversation, left_at__isnull=True
        ).values_list("account_id", flat=True)
    push(
        school,
        accounts,
        {"kind": "message", "conversation": str(conversation.public_id), **(data or {})},
    )


def _notify(school, account, conversation, message, *, mentioned=()) -> None:
    """One bell notice per conversation while it's unread: a new message updates it rather
    than adding another. Muted conversations stay quiet unless you're @mentioned; quiet hours
    keep the phone, SMS and email quiet (the bell still updates) unless the office wrote."""
    from apps.notifications.events import NEW_MESSAGE
    from apps.notifications.models import Notification

    from . import notify as notifier

    link = f"/messages/{conversation.public_id}"
    who = account.user.full_name
    if conversation.kind == Conversation.Kind.GROUP:
        title = f"{who} in {conversation.name}"
    elif conversation.status == Conversation.Status.REQUEST:
        title = f"Message request from {who}"
    else:
        title = f"Message from {who}"
    body = _preview_text(message, 120)
    mentioned_ids = {p.pk for p in mentioned}
    people = list(
        Participant.objects.select_related("account__user", "account__role")
        .filter(conversation=conversation, left_at__isnull=True)
        .exclude(account=account)
    )
    prefs = chat_people.preferences_for([p.account_id for p in people])
    office = chat_people.breaks_quiet(account)
    now = timezone.now()
    for person in people:
        mention = person.account_id in mentioned_ids
        if is_muted(person.muted_until, now=now) and not mention:
            continue
        quiet = chat_people.quiet_now(prefs[person.account_id], now=now) and not office
        heading = f"{who} mentioned you in {conversation.name}" if mention else title
        user = person.account.user
        unread = Notification.objects.filter(
            recipient=user, event=NEW_MESSAGE, link=link, read_at__isnull=True
        ).first()
        if unread is not None:
            unread.title, unread.body = heading[:200], body
            unread.save(update_fields=["title", "body", "updated_at"])
            # The live "message" push already tells their open tabs; the phone gets the newer
            # message in place of the older one (same tag).
            if person.account.status == SchoolAccount.Status.ACTIVE and not quiet:
                notifier.push_to(
                    school,
                    NEW_MESSAGE,
                    notifier.wants_push([person.account], NEW_MESSAGE),
                    title=heading,
                    body=body,
                    link=link,
                    key=f"chat:{conversation.public_id}:{message.public_id}",
                )
            continue
        notifier.notify(
            school,
            NEW_MESSAGE,
            accounts=[person.account],
            title=heading,
            body=body,
            link=link,
            dedupe=f"chat:{conversation.public_id}:{message.public_id}",
            sms_text=f"{heading}: {body}",
            in_app_only=quiet,
        )


def _preview_text(message: ChatMessage, length: int = 60) -> str:
    """What a notification or the list shows for a message."""
    if message.deleted_at is not None:
        return "This message was deleted"
    kind = message.attachment.content_type if message.attachment_id else ""
    return preview_text(message.body, kind, length)


def preview_text(body: str, content_type: str | None, length: int = 60) -> str:
    if (content_type or "").startswith("audio/"):
        return "🎤 Voice note"
    if (content_type or "").startswith("image/"):
        return f"📷 {rules.snippet(body, length - 2)}" if body.strip() else "📷 Photo"
    if content_type and not body.strip():
        return "📎 File"
    return rules.snippet(body, length)


def system(conversation: Conversation, text: str) -> ChatMessage:
    message = ChatMessage.objects.create(conversation=conversation, body=text, is_system=True)
    Conversation.objects.filter(pk=conversation.pk).update(last_message_at=message.created_at)
    return message


def mark_read(participant: Participant, *, school=None) -> None:
    conversation = participant.conversation
    latest = ChatMessage.objects.filter(conversation=conversation).aggregate(
        last=Max("created_at")
    )["last"]
    now = timezone.now()
    before = participant.last_read_at
    Participant.objects.filter(pk=participant.pk).update(
        last_read_at=latest or now, delivered_at=now
    )
    _bell_read(participant.account, conversation, now)
    if school is not None and latest is not None and (before is None or latest > before):
        _tell_senders(school, conversation, participant.account_id, since=before)


def _tell_senders(school, conversation, reader_pk: int, *, since) -> None:
    """The ticks changed: the people whose messages were just delivered or read."""
    newer = ChatMessage.objects.filter(conversation=conversation, sender__isnull=False).exclude(
        sender_id=reader_pk
    )
    if since is not None:
        newer = newer.filter(created_at__gt=since)
    senders = set(newer.values_list("sender_id", flat=True).distinct()[:500])
    if senders:
        _live(school, conversation, {"kind": "receipt"}, accounts=senders)


def mark_delivered(account, *, school=None) -> int:
    """The app fetched the list or the counts: everything up to now has reached this person
    (the second tick). Tells the senders whose messages were waiting."""
    now = timezone.now()
    waiting = list(
        Participant.objects.select_related("conversation")
        .filter(account=account, left_at__isnull=True, conversation__last_message_at__isnull=False)
        .filter(
            Q(delivered_at__isnull=True) | Q(delivered_at__lt=F("conversation__last_message_at"))
        )[:50]
    )
    if not waiting:
        return 0
    Participant.objects.filter(pk__in=[p.pk for p in waiting]).update(delivered_at=now)
    if school is not None:
        for item in waiting:
            _tell_senders(school, item.conversation, account.pk, since=item.delivered_at)
    return len(waiting)


def is_member(account_pk: int, conversation_id: str) -> list[int] | None:
    """For the live connection (typing): the other people in the conversation, or None if
    this person isn't in it."""
    try:
        conversation_id = uuid.UUID(str(conversation_id))
    except ValueError:
        return None
    found = (
        Participant.objects.filter(
            conversation__public_id=conversation_id, account_id=account_pk, left_at__isnull=True
        )
        .select_related("conversation")
        .first()
    )
    if found is None:
        return None
    conversation = found.conversation
    if conversation.status != Conversation.Status.ACCEPTED:
        return None  # no typing in a request
    return list(
        Participant.objects.filter(conversation=conversation, left_at__isnull=True)
        .exclude(account_id=account_pk)
        .values_list("account_id", flat=True)[:500]
    )


def add_people(account, conversation: Conversation, people: list[SchoolAccount]) -> int:
    _group_admin(account, conversation)
    _check_contacts(account, people)
    added = 0
    with atomic():
        for person in people:
            found, created = Participant.objects.get_or_create(
                conversation=conversation, account=person
            )
            if not created and found.left_at is not None:
                found.left_at = None
                found.save(update_fields=["left_at", "updated_at"])
                created = True
            if created:
                added += 1
                system(conversation, f"{account.user.full_name} added {person.user.full_name}")
    return added


def remove_person(account, conversation: Conversation, person: SchoolAccount) -> None:
    if person.pk != account.pk:
        _group_admin(account, conversation)
    with atomic():
        Participant.objects.filter(conversation=conversation, account=person).update(
            left_at=timezone.now()
        )
        text = (
            f"{person.user.full_name} left"
            if person.pk == account.pk
            else f"{account.user.full_name} removed {person.user.full_name}"
        )
        system(conversation, text)


def update_group(
    account, conversation: Conversation, *, name: str | None = None, admins_only: bool | None = None
) -> Conversation:
    """A group admin renames the group or changes who may post (everyone / admins only)."""
    _group_admin(account, conversation)
    who = account.user.full_name
    with atomic():
        if name is not None and name.strip() and name.strip() != conversation.name:
            conversation.name = name.strip()
            conversation.save(update_fields=["name", "updated_at"])
            system(conversation, f"{who} renamed the group “{conversation.name}”")
        if admins_only is not None and admins_only != conversation.admins_only:
            conversation.admins_only = admins_only
            conversation.save(update_fields=["admins_only", "updated_at"])
            system(
                conversation,
                f"{who} made it admins only: only the group’s admins can post"
                if admins_only
                else f"{who} let everyone in the group post",
            )
    return conversation


def _group_admin(account, conversation: Conversation) -> None:
    if conversation.kind != Conversation.Kind.GROUP:
        raise ApiError("People can only be added to group chats.", code="not_a_group")
    if not Participant.objects.filter(
        conversation=conversation, account=account, is_admin=True, left_at__isnull=True
    ).exists():
        raise ApiError(
            "Only the group’s admins can change the group.", code="permission_denied", status=403
        )


def participants(conversation: Conversation):
    return Participant.objects.select_related("account__user", "account__role").filter(
        conversation=conversation, left_at__isnull=True
    )
