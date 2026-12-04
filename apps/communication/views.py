"""Communication API (school addresses only): notifications (07/03), announcements (07/01,
07/02), message templates (07/06), messages & chat (07/04, 07/05)."""

from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.access.models import SchoolAccount
from apps.audit.services import record_event
from apps.campuses import services as campus_services
from apps.core.errors import ApiError, NotFoundError
from apps.core.files import set_download
from apps.core.pagination import PagePagination
from apps.notifications.events import SCHOOL_CATEGORIES

from . import rules
from . import serializers as s
from .models import (
    Announcement,
    Attachment,
    ChatMessage,
    ChatSettings,
    Conversation,
    MessageReport,
    MessageTemplate,
)
from .services import (
    announcements,
    chat,
    chat_actions,
    chat_people,
    common,
    notify,
    push,
    templates,
)

TAGS = {
    "notifications": ["School · notifications"],
    "announcements": ["School · announcements"],
    "templates": ["School · message templates"],
    "messages": ["School · messages"],
}


def _query(serializer_class, data):
    found = serializer_class(data=data)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _file(attachment: Attachment) -> HttpResponse:
    response = HttpResponse(bytes(attachment.content), content_type=attachment.content_type)
    return set_download(response, attachment.filename)


# --- notifications ------------------------------------------------------------------------------


class NotificationListView(SchoolViewMixin, APIView):
    permission_required = None

    @extend_schema(
        tags=TAGS["notifications"],
        summary="My notifications (07/03)",
        parameters=[
            OpenApiParameter("filter", enum=["all", "unread"]),
            OpenApiParameter("category", enum=list(SCHOOL_CATEGORIES)),
        ],
    )
    def get(self, request):
        queryset = notify.mine(self.account)
        if request.query_params.get("filter") == "unread":
            queryset = queryset.filter(read_at__isnull=True)
        if request.query_params.get("category") in SCHOOL_CATEGORIES:
            queryset = queryset.filter(category=request.query_params["category"])
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        response = paginator.get_paginated_response([s.notification_data(n) for n in page])
        response.data["unread"] = notify.unread_counts(self.account)
        return response


class NotificationCountView(SchoolViewMixin, APIView):
    """The bell's red dot, and the Messages badge."""

    permission_required = None

    @extend_schema(tags=TAGS["notifications"], summary="Unread counts")
    def get(self, request):
        messages = requests = None
        if "messaging" in self.school.enabled_modules:
            # The app asking means it's open: messages so far have reached this person.
            chat.mark_delivered(self.account, school=self.school)
            messages = chat.total_unread(self.account)
            requests = chat.request_count(self.account)
        return Response(
            {
                **notify.unread_counts(self.account),
                "messages": messages,
                "message_requests": requests,
            }
        )


class NotificationReadView(SchoolViewMixin, APIView):
    permission_required = None

    @extend_schema(tags=TAGS["notifications"], summary="Mark one as read", request=None)
    def post(self, request, notification_id):
        if (
            not notify.mark_read(self.account, notification_id)
            and not notify.mine(self.account).filter(public_id=notification_id).exists()
        ):
            raise NotFoundError("That notification doesn’t exist.")
        return Response(notify.unread_counts(self.account))


class NotificationReadAllView(SchoolViewMixin, APIView):
    permission_required = None

    @extend_schema(tags=TAGS["notifications"], summary="Mark all as read", request=None)
    def post(self, request):
        marked = notify.mark_read(self.account)
        return Response({"marked_read": marked, **notify.unread_counts(self.account)})


class PreferencesView(SchoolViewMixin, APIView):
    permission_required = None

    @extend_schema(tags=TAGS["notifications"], summary="My notification settings")
    def get(self, request):
        return Response({"results": notify.preferences(self.account, self.school.enabled_modules)})

    @extend_schema(
        tags=TAGS["notifications"], summary="Save preferences", request=s.PreferencesSerializer
    )
    def put(self, request):
        values = _query(s.PreferencesSerializer, request.data)
        notify.save_preferences(self.account, values["preferences"], self.school.enabled_modules)
        return Response({"results": notify.preferences(self.account, self.school.enabled_modules)})


class PushView(SchoolViewMixin, APIView):
    """Phone notifications on this device (P1). GET ?endpoint= says whether it's on here."""

    permission_required = None

    @extend_schema(tags=TAGS["notifications"], summary="Phone notifications: status")
    def get(self, request):
        endpoint = request.query_params.get("endpoint", "")[:1000]
        return Response(push.status(self.account, endpoint))

    @extend_schema(
        tags=TAGS["notifications"],
        summary="Turn on phone notifications on this device",
        request=s.PushSubscribeSerializer,
    )
    def post(self, request):
        from apps.access.services.sessions import current_device_id

        values = _query(s.PushSubscribeSerializer, request.data)
        push.subscribe(
            self.account,
            current_device_id(request),
            endpoint=values["endpoint"],
            p256dh=values["keys"]["p256dh"],
            auth=values["keys"]["auth"],
        )
        return Response(
            push.status(self.account, values["endpoint"]), status=status.HTTP_201_CREATED
        )

    @extend_schema(
        tags=TAGS["notifications"],
        summary="Turn off phone notifications on this device",
        request=s.PushEndpointSerializer,
    )
    def delete(self, request):
        values = _query(s.PushEndpointSerializer, request.data)
        if values.get("endpoint"):
            push.unsubscribe(self.account, values["endpoint"])
        return Response(push.status(self.account))


class PushTestView(SchoolViewMixin, APIView):
    permission_required = None

    @extend_schema(tags=TAGS["notifications"], summary="Send a test to my phones")
    def post(self, request):
        from django.core.cache import cache

        from .tasks import send_push

        if not push.available():
            raise ApiError(
                "Phone notifications aren't set up for this school yet.",
                code="push_off",
                status=409,
            )
        key = f"push-test:{self.school.pk}:{self.account.pk}"
        tries = cache.get(key, 0)
        if tries >= 3:
            raise ApiError(
                "You've sent 3 tests in the last 10 minutes. Try again later.",
                code="too_many_tests",
                status=429,
            )
        cache.set(key, tries + 1, 600)
        data = push.payload(
            self.school,
            title="Phone notifications are on",
            body=f"You'll get {self.school.name}'s notifications on this device.",
            link="/notifications",
            tag="push-test",
            kind="test",
        )
        send_push.delay(
            self.school.pk, [self.account.pk], data, f"test:{timezone.now().timestamp()}"
        )
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


# --- attachments --------------------------------------------------------------------------------


class AttachmentUploadView(SchoolViewMixin, APIView):
    """For announcements (07/02) and chat: a PDF, PNG or JPEG up to 10 MB, or (C1, chat) a
    voice note: kind=voice with the recording's length in seconds (two minutes at most)."""

    permission_required = None
    parser_classes = [MultiPartParser]

    @extend_schema(
        tags=TAGS["announcements"],
        summary="Attach a file",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                    "kind": {"type": "string", "enum": ["file", "voice"]},
                    "duration": {"type": "number"},
                },
            }
        },
    )
    def post(self, request):
        upload = request.FILES.get("file")
        if upload is None:
            raise ApiError("Choose a file.", code="invalid", extra={"file": ["Choose a file."]})
        voice = request.data.get("kind") == "voice"
        attachment = common.store_attachment(
            upload, by=request.user, voice=voice, duration=request.data.get("duration")
        )
        return Response(s.attachment_data(attachment), status=status.HTTP_201_CREATED)


# --- announcements ------------------------------------------------------------------------------


def _announcement(view, announcement_id) -> Announcement:
    found = (
        Announcement.objects.select_related("author", "attachment")
        .filter(public_id=announcement_id)
        .first()
    )
    if found is None or not announcements.visible(view.account, found):
        raise NotFoundError("We couldn’t find that announcement.")
    return found


def _data(view, item: Announcement, read: bool) -> dict:
    manage = announcements.can_manage(view.account) or item.author_id == view.request.user.pk
    return s.announcement_data(
        item, tags=announcements.audience_tags(item), read=read, stats=manage
    )


class AnnouncementListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("announcements", "view"), "POST": ("announcements", "create")}

    @extend_schema(
        tags=TAGS["announcements"],
        summary="Announcements feed (07/01)",
        parameters=[
            OpenApiParameter("audience", enum=list(rules.AUDIENCES)),
            OpenApiParameter("q"),
        ],
    )
    def get(self, request):
        queryset = announcements.feed(
            self.account,
            audience_filter=request.query_params.get("audience", ""),
            q=request.query_params.get("q", ""),
        )
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        read = announcements.read_ids(self.account, page)
        return paginator.get_paginated_response(
            [_data(self, item, item.pk in read) for item in page]
        )

    @extend_schema(
        tags=TAGS["announcements"],
        summary="New announcement (07/02)",
        request=s.AnnouncementInputSerializer,
    )
    def post(self, request):
        values = _query(s.AnnouncementInputSerializer, request.data)
        item = announcements.save(
            values, account=self.account, request=request._request, school=self.school
        )
        item.refresh_from_db()
        return Response(_data(self, item, False), status=status.HTTP_201_CREATED)


class AnnouncementSideView(SchoolViewMixin, APIView):
    """Scheduled & drafts, and Reach."""

    permission_required = ("announcements", "view")

    @extend_schema(tags=TAGS["announcements"], summary="Scheduled & drafts, reach")
    def get(self, request):
        pending = announcements.pending(self.account)
        return Response(
            {
                "pending": [
                    {
                        "id": str(a.public_id),
                        "title": a.title,
                        "status": a.status,
                        "scheduled_for": a.scheduled_for,
                        "updated_at": a.updated_at,
                    }
                    for a in pending[:20]
                ],
                "reach": announcements.reach() if announcements.can_manage(self.account) else None,
            }
        )


class AnnouncementOptionsView(SchoolViewMixin, APIView):
    permission_required = ("announcements", "create")

    @extend_schema(tags=TAGS["announcements"], summary="What the form chooses from")
    def get(self, request):
        whole = common.whole_school(self.account)
        return Response(
            {
                "audiences": [
                    {"key": k, "label": v}
                    for k, v in rules.AUDIENCES.items()
                    if (whole or k == "classes") and k != "guardians"  # from Students (G4)
                ],
                "channels": [
                    {"key": k, "label": v} for k, v in rules.CHANNELS.items() if whole or k == "app"
                ],
                "classes": [
                    {"id": str(c.public_id), "name": c.name}
                    for c in announcements.classes_for_form(self.account)
                ],
                "templates": [s.template_data(t) for t in MessageTemplate.objects.filter(key="")],
                "can_pin": whole,
                # Multi-Campus: post to one campus (limited staff must), or the whole school.
                "campuses": campus_services.choices(self.account),
                "campus_required": campus_services.allowed(self.account) is not None,
            }
        )


class EstimateView(SchoolViewMixin, APIView):
    permission_required = ("announcements", "create")

    @extend_schema(
        tags=TAGS["announcements"],
        summary="Recipients and SMS credits",
        request=s.EstimateSerializer,
    )
    def post(self, request):
        values = _query(s.EstimateSerializer, request.data)
        name = templates.school_values(self.school)["school_name"]
        return Response(
            announcements.estimate(
                values["audience"],
                values.get("classes", []),
                values["include_parents"],
                values["include_class_teachers"],
                title=values["title"],
                body=values["body"],
                school_name=name,
                campus=announcements.campus_for(self.account, values.get("campus")),
                students=values.get("students", []),
            )
        )


class AnnouncementDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("announcements", "view"),
        "PATCH": ("announcements", "create"),
        "DELETE": ("announcements", "create"),
    }

    def _own(self, item: Announcement) -> None:
        if not (announcements.can_manage(self.account) or item.author_id == self.request.user.pk):
            raise ApiError(
                "Only the author (or the office) can change this.",
                code="permission_denied",
                status=403,
            )

    @extend_schema(tags=TAGS["announcements"], summary="An announcement")
    def get(self, request, announcement_id):
        item = _announcement(self, announcement_id)
        read = item.pk in announcements.read_ids(self.account, [item])
        return Response(_data(self, item, read))

    @extend_schema(
        tags=TAGS["announcements"],
        summary="Edit a draft or scheduled announcement",
        request=s.AnnouncementUpdateSerializer,
    )
    def patch(self, request, announcement_id):
        item = _announcement(self, announcement_id)
        self._own(item)
        values = _query(s.AnnouncementUpdateSerializer, request.data)
        announcements.save(
            values,
            account=self.account,
            announcement=item,
            request=request._request,
            school=self.school,
        )
        item.refresh_from_db()
        return Response(_data(self, item, False))

    @extend_schema(
        tags=TAGS["announcements"],
        summary="Delete a draft (or unpin / remove a sent one, for the office)",
    )
    def delete(self, request, announcement_id):
        item = _announcement(self, announcement_id)
        self._own(item)
        if item.status == Announcement.Status.SENT and not announcements.can_manage(self.account):
            raise ApiError(
                "Sent announcements are removed by the office.",
                code="permission_denied",
                status=403,
            )
        item.delete(by=request.user)
        record_event(
            "communication.announcement_deleted",
            actor=request.user,
            target=item,
            summary=item.title,
            request=request._request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class AnnouncementReadView(SchoolViewMixin, APIView):
    permission_required = ("announcements", "view")

    @extend_schema(tags=TAGS["announcements"], summary="Mark as read", request=None)
    def post(self, request, announcement_id):
        announcements.mark_read(self.account, _announcement(self, announcement_id))
        return Response({"read": True})


class AnnouncementAttachmentView(SchoolViewMixin, APIView):
    permission_required = ("announcements", "view")

    @extend_schema(
        tags=TAGS["announcements"],
        summary="Download the attachment",
        responses={(200, "application/octet-stream"): bytes},
    )
    def get(self, request, announcement_id):
        item = _announcement(self, announcement_id)
        if item.attachment is None:
            raise NotFoundError("This announcement has no attachment.")
        return _file(item.attachment)


# --- templates ----------------------------------------------------------------------------------


def _template(template_id) -> MessageTemplate:
    found = MessageTemplate.objects.filter(public_id=template_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that template.")
    return found


class TemplateListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("announcements", "view"), "POST": ("settings", "edit")}

    @extend_schema(tags=TAGS["templates"], summary="Message templates (07/06)")
    def get(self, request):
        enabled = self.school.enabled_modules
        shown = [
            t
            for t in templates.all_templates()
            if t.trigger is None or t.trigger.module is None or t.trigger.module in enabled
        ]
        return Response(
            {"results": [s.template_data(t) for t in shown], "placeholders": rules.PLACEHOLDERS}
        )

    @extend_schema(
        tags=TAGS["templates"], summary="New template", request=s.TemplateInputSerializer
    )
    def post(self, request):
        values = _query(s.TemplateInputSerializer, request.data)
        made = templates.save(values, by=request.user, request=request._request)
        return Response(s.template_data(made), status=status.HTTP_201_CREATED)


class TemplateDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("announcements", "view"),
        "PATCH": ("settings", "edit"),
        "DELETE": ("settings", "edit"),
    }

    @extend_schema(tags=TAGS["templates"], summary="A template")
    def get(self, request, template_id):
        return Response(s.template_data(_template(template_id)))

    @extend_schema(
        tags=TAGS["templates"], summary="Save template", request=s.TemplateUpdateSerializer
    )
    def patch(self, request, template_id):
        template = _template(template_id)
        values = _query(s.TemplateUpdateSerializer, request.data)
        templates.save(values, template=template, by=request.user, request=request._request)
        return Response(s.template_data(_template(template_id)))

    @extend_schema(tags=TAGS["templates"], summary="Delete one of the school's templates")
    def delete(self, request, template_id):
        templates.delete(_template(template_id), by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TemplatePreviewView(SchoolViewMixin, APIView):
    permission_required = ("announcements", "view")

    @extend_schema(
        tags=TAGS["templates"],
        summary="Preview text with sample values",
        request=s.PreviewSerializer,
    )
    def post(self, request):
        text = _query(s.PreviewSerializer, request.data)["text"]
        filled = rules.preview(text)
        return Response({"preview": filled, "sms_info": rules.sms_info(filled)})


class TemplateTestView(SchoolViewMixin, APIView):
    permission_required = ("settings", "edit")

    @extend_schema(tags=TAGS["templates"], summary="Send test to me", request=s.TestSendSerializer)
    def post(self, request, template_id):
        channel = _query(s.TestSendSerializer, request.data)["channel"]
        to = templates.send_test(self.school, _template(template_id), channel, self.account)
        return Response({"sent_to": to})


# --- messages -----------------------------------------------------------------------------------

MESSAGES_VIEW = ("messages", "view")
MESSAGES_SEND = ("messages", "create")
MESSAGES_REVIEW = ("messages", "delete")  # Reports (C1): the office's safeguarding review


def _conversation_data(view, item: Conversation, *, participant=None) -> dict:
    others = [p.account for p in chat.participants(item) if p.account_id != view.account.pk]
    if item.kind == Conversation.Kind.DIRECT:
        other = others[0] if others else None
        title = other.user.full_name if other else "Conversation"
        subtitle = chat.describe(other) if other else ""
    else:
        title = item.name
        subtitle = f"{len(others) + 1} people"
    if participant is None:
        last_read = getattr(item, "my_last_read", None)
        muted_until = getattr(item, "my_muted_until", None)
        archived = getattr(item, "my_archived_at", None) is not None
    else:
        last_read, muted_until = participant.last_read_at, participant.muted_until
        archived = participant.archived_at is not None
    if hasattr(item, "last_body"):
        if getattr(item, "last_deleted", None) is not None:
            last = "This message was deleted"
        else:
            last = chat.preview_text(item.last_body or "", getattr(item, "last_type", None))
    else:
        found = ChatMessage.objects.filter(conversation=item).order_by("-created_at", "-id")
        found = found.select_related("attachment").defer("attachment__content").first()
        last = chat._preview_text(found) if found else ""
    muted = chat.is_muted(muted_until)
    return {
        "id": str(item.public_id),
        "kind": item.kind,
        "title": title,
        "subtitle": subtitle,
        "initials": s.initials(title),
        "admins_only": item.admins_only,
        "last_message": last,
        "last_message_at": item.last_message_at,
        "unread": chat.unread_count(view.account, item, last_read),
        # C1
        "status": item.status,
        "requested_by_me": item.requested_by_id == view.account.pk,
        "muted": muted,
        "muted_until": muted_until if muted else None,
        "archived": archived,
    }


def _membership(view, conversation_id):
    return chat.membership(view.account, conversation_id)


def _message(view, conversation_id, message_id):
    item, participant = _membership(view, conversation_id)
    return item, participant, chat_actions.find(item, message_id)


class ConversationListView(SchoolViewMixin, APIView):
    permission_required = {"GET": MESSAGES_VIEW, "POST": MESSAGES_SEND}

    @extend_schema(
        tags=TAGS["messages"],
        summary="My conversations (07/04)",
        parameters=[
            OpenApiParameter(
                "tab",
                enum=["all", "unread", "parents", "staff", "groups", "archived", "requests"],
            ),
            OpenApiParameter("q"),
        ],
    )
    def get(self, request):
        chat.mark_delivered(self.account, school=self.school)
        queryset = chat.mine(
            self.account,
            tab=request.query_params.get("tab", "all"),
            q=request.query_params.get("q", ""),
        )
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([_conversation_data(self, c) for c in page])

    @extend_schema(
        tags=TAGS["messages"],
        summary="New message or group chat (07/05)",
        request=s.NewConversationSerializer,
    )
    def post(self, request):
        values = _query(s.NewConversationSerializer, request.data)
        if values["kind"] == "direct":
            if values.get("to") is None:
                raise ApiError(
                    "Choose who to message.",
                    code="invalid",
                    extra={"to": ["Choose who to message."]},
                )
            item = chat.start_direct(self.account, values["to"])
        else:
            item = chat.start_group(
                self.account,
                name=values.get("name", ""),
                members=values.get("members", []),
                admins_only=values["admins_only"],
            )
        if values.get("text", "").strip():
            chat.post(self.account, item, values["text"], school=self.school)
        item.refresh_from_db()
        return Response(_conversation_data(self, item), status=status.HTTP_201_CREATED)


class ContactsView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_SEND

    @extend_schema(
        tags=TAGS["messages"],
        summary="People I can message",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("kind", enum=["staff", "parent", "student"]),
        ],
    )
    def get(self, request):
        queryset = chat.contactable(self.account)
        text = request.query_params.get("q", "").strip()
        if text:
            queryset = queryset.filter(user__full_name__icontains=text)
        if request.query_params.get("kind") in ("staff", "parent", "student"):
            queryset = queryset.filter(role__kind=request.query_params["kind"])
        return Response(
            {
                "results": [
                    s.person(a, describe=chat.describe)
                    for a in queryset.order_by("user__full_name")[:30]
                ]
            }
        )


class QuickGroupsView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_SEND

    @extend_schema(tags=TAGS["messages"], summary="Quick add groups")
    def get(self, request):
        groups = chat.quick_groups(self.account)
        ids = {pk for g in groups for pk in g["accounts"]}
        public = dict(SchoolAccount.objects.filter(pk__in=ids).values_list("pk", "public_id"))
        return Response(
            {
                "results": [
                    {
                        "key": g["key"],
                        "label": g["label"],
                        "people": [str(public[pk]) for pk in g["accounts"]],
                    }
                    for g in groups
                ]
            }
        )


def _messages_data(view, item: Conversation, page, people) -> list[dict]:
    receipts = chat.receipts_for(view.account, item, page)
    names = {str(p.account.public_id): p.account.user.full_name for p in people}
    admin = any(p.is_admin and p.account_id == view.account.pk for p in people)
    now = timezone.now()
    return [
        s.message_data(
            m,
            me=view.account,
            receipt=receipts.get(m.pk),
            names=names,
            reactions=chat_actions.reactions_data(m, view.account),
            can_delete=rules.may_delete(
                mine=m.sender_id == view.account.pk,
                group_admin=admin and item.kind == Conversation.Kind.GROUP,
                sent_at=m.created_at,
                now=now,
                deleted=m.deleted_at is not None,
                system=m.is_system,
            ),
        )
        for m in page
    ]


def _office_hours(view, item: Conversation, people) -> str:
    """Families see the school's office hours in a conversation with staff (C1)."""
    if view.account.role.kind == "staff" or item.kind != Conversation.Kind.DIRECT:
        return ""
    if not any(p.account.role.kind == "staff" for p in people):
        return ""
    return ChatSettings.current().office_hours


class ConversationView(SchoolViewMixin, APIView):
    permission_required = {"GET": MESSAGES_VIEW, "POST": MESSAGES_SEND, "PATCH": MESSAGES_SEND}

    @extend_schema(
        tags=TAGS["messages"],
        summary="A conversation's messages",
        parameters=[
            OpenApiParameter("before", description="Message id: older ones"),
            OpenApiParameter("after", description="Message id: newer ones (polling)"),
            OpenApiParameter("around", description="Message id: a search result in context"),
        ],
    )
    def get(self, request, conversation_id):
        item, participant = _membership(self, conversation_id)

        def pivot(name):
            value = request.query_params.get(name)
            if not value:
                return None
            found = ChatMessage.objects.filter(conversation=item, public_id=value).first()
            if found is None:
                raise NotFoundError("That message isn’t in this conversation.")
            return found

        page = chat.messages(
            item, before=pivot("before"), after=pivot("after"), around=pivot("around")
        )
        data = _conversation_data(self, item, participant=participant)
        my_last_read = participant.last_read_at
        chat_people.seen(self.school.pk, self.account.pk)
        # A member of staff opening a family's request doesn't tell them it was read.
        waiting = item.status != Conversation.Status.ACCEPTED and not data["requested_by_me"]
        if not waiting:
            chat.mark_read(participant, school=self.school)
        people = list(chat.participants(item))
        is_admin = any(p.is_admin and p.account_id == self.account.pk for p in people)
        pinned = None
        if item.pinned_message_id:
            found = (
                ChatMessage.objects.select_related("sender__user", "attachment")
                .defer("attachment__content", "attachment__thumbnail")
                .filter(pk=item.pinned_message_id, deleted_at__isnull=True)
                .first()
            )
            if found is not None:
                pinned = {
                    "id": str(found.public_id),
                    "sender": found.sender.user.full_name if found.sender_id else "",
                    "body": chat._preview_text(found, 120),
                }
        presence = None
        if item.kind == Conversation.Kind.DIRECT:
            other = next((p.account for p in people if p.account_id != self.account.pk), None)
            if other is not None:
                presence = chat_people.presence(self.school.pk, self.account, other)
        return Response(
            {
                "conversation": {**data, "unread": data["unread"] if waiting else 0},
                "people": [
                    {**s.person(p.account, describe=chat.describe), "is_admin": p.is_admin}
                    for p in people
                ],
                "can_post": chat.can_post(self.account, item, is_admin=is_admin),
                "is_admin": is_admin,
                "can_pin": item.kind == Conversation.Kind.DIRECT or is_admin,
                "messages": _messages_data(self, item, page, people),
                "last_read_at": my_last_read,
                "pinned": pinned,
                "presence": presence,
                "office_hours": _office_hours(self, item, people),
            }
        )

    @extend_schema(tags=TAGS["messages"], summary="Send", request=s.SendSerializer)
    def post(self, request, conversation_id):
        item, _ = _membership(self, conversation_id)
        values = _query(s.SendSerializer, request.data)
        reply_to = None
        if values.get("reply_to"):
            reply_to = chat_actions.find(item, values["reply_to"])
        message = chat.post(
            self.account,
            item,
            values["text"],
            attachment=values.get("attachment"),
            school=self.school,
            reply_to=reply_to,
            mentions=values.get("mentions") or [],
            client_id=values.get("client_id"),
        )
        message = chat._page_queryset(item).get(pk=message.pk)
        people = list(chat.participants(item))
        return Response(
            _messages_data(self, item, [message], people)[0], status=status.HTTP_201_CREATED
        )

    @extend_schema(
        tags=TAGS["messages"],
        summary="Rename a group or change who may post (group admins)",
        request=s.GroupUpdateSerializer,
    )
    def patch(self, request, conversation_id):
        item, participant = _membership(self, conversation_id)
        values = _query(s.GroupUpdateSerializer, request.data)
        chat.update_group(
            self.account, item, name=values.get("name"), admins_only=values.get("admins_only")
        )
        return Response(_conversation_data(self, item, participant=participant))


class ConversationReadView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_VIEW

    @extend_schema(tags=TAGS["messages"], summary="Mark as read", request=None)
    def post(self, request, conversation_id):
        item, participant = _membership(self, conversation_id)
        if item.status == Conversation.Status.ACCEPTED or item.requested_by_id == self.account.pk:
            chat.mark_read(participant, school=self.school)
        return Response({"unread": 0})


class ConversationSettingsView(SchoolViewMixin, APIView):
    """Mute (8 hours, a week, always) or archive, for you only (C1)."""

    permission_required = MESSAGES_VIEW

    @extend_schema(
        tags=TAGS["messages"], summary="Mute or archive", request=s.ConversationSettingsSerializer
    )
    def patch(self, request, conversation_id):
        item, participant = _membership(self, conversation_id)
        values = _query(s.ConversationSettingsSerializer, request.data)
        if "mute" in values:
            chat_actions.set_mute(participant, None if values["mute"] == "off" else values["mute"])
        if "archived" in values:
            chat_actions.set_archived(participant, values["archived"])
        return Response(_conversation_data(self, item, participant=participant))


class RequestAnswerView(SchoolViewMixin, APIView):
    """A family's first message to you: accept it (you can reply) or decline it (C1)."""

    permission_required = MESSAGES_SEND

    @extend_schema(
        tags=TAGS["messages"],
        summary="Accept or decline a message request",
        request=s.RequestAnswerSerializer,
    )
    def post(self, request, conversation_id):
        item, participant = _membership(self, conversation_id)
        accept = _query(s.RequestAnswerSerializer, request.data)["accept"]
        chat.answer_request(self.account, item, accept=accept, school=self.school)
        if accept:
            chat.mark_read(participant, school=self.school)
        item.refresh_from_db()
        return Response(_conversation_data(self, item, participant=participant))


class PinView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_SEND

    @extend_schema(tags=TAGS["messages"], summary="Pin or unpin a message", request=s.PinSerializer)
    def put(self, request, conversation_id):
        item, _ = _membership(self, conversation_id)
        value = _query(s.PinSerializer, request.data)["message"]
        message = chat_actions.find(item, value) if value else None
        chat_actions.pin(self.account, item, message, school=self.school)
        return Response({"pinned": str(message.public_id) if message else None})


class PresenceView(SchoolViewMixin, APIView):
    """Online or last seen, for a direct conversation (C1)."""

    permission_required = MESSAGES_VIEW

    @extend_schema(tags=TAGS["messages"], summary="Online / last seen")
    def get(self, request, conversation_id):
        item, _ = _membership(self, conversation_id)
        chat_people.seen(self.school.pk, self.account.pk)
        if item.kind != Conversation.Kind.DIRECT:
            return Response({"presence": None})
        other = next(
            (p.account for p in chat.participants(item) if p.account_id != self.account.pk), None
        )
        if other is None:
            return Response({"presence": None})
        return Response({"presence": chat_people.presence(self.school.pk, self.account, other)})


class ConversationSearchView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_VIEW

    @extend_schema(
        tags=TAGS["messages"], summary="Search a conversation", parameters=[OpenApiParameter("q")]
    )
    def get(self, request, conversation_id):
        item, _ = _membership(self, conversation_id)
        found = chat_actions.search_in(item, request.query_params.get("q", ""))
        return Response({"results": [_hit(m) for m in found]})


def _hit(m, conversation=None) -> dict:
    data = {
        "id": str(m.public_id),
        "body": rules.snippet(m.body, 160),
        "sender": m.sender.user.full_name if m.sender_id else "",
        "created_at": m.created_at,
    }
    if conversation is not None:
        data["conversation"] = conversation
    return data


class MessageSearchView(SchoolViewMixin, APIView):
    """Messages in all your conversations (C1)."""

    permission_required = MESSAGES_VIEW

    @extend_schema(
        tags=TAGS["messages"], summary="Search all messages", parameters=[OpenApiParameter("q")]
    )
    def get(self, request):
        found = chat_actions.search_all(self.account, request.query_params.get("q", ""))
        titles: dict[int, str] = {}
        results = []
        for m in found:
            if m.conversation_id not in titles:
                titles[m.conversation_id] = _conversation_data(self, m.conversation)["title"]
            results.append(
                _hit(
                    m,
                    {"id": str(m.conversation.public_id), "title": titles[m.conversation_id]},
                )
            )
        return Response({"results": results})


class MessageView(SchoolViewMixin, APIView):
    """Edit (15 minutes) or delete for everyone (24 hours) a message (C1)."""

    permission_required = {"PATCH": MESSAGES_SEND, "DELETE": MESSAGES_SEND}

    @extend_schema(tags=TAGS["messages"], summary="Edit a message", request=s.EditSerializer)
    def patch(self, request, conversation_id, message_id):
        item, _, message = _message(self, conversation_id, message_id)
        text = _query(s.EditSerializer, request.data)["text"]
        chat_actions.edit(
            self.account, item, message, text, school=self.school, request=request._request
        )
        message = chat._page_queryset(item).get(pk=message.pk)
        return Response(_messages_data(self, item, [message], list(chat.participants(item)))[0])

    @extend_schema(tags=TAGS["messages"], summary="Delete a message for everyone")
    def delete(self, request, conversation_id, message_id):
        item, _, message = _message(self, conversation_id, message_id)
        chat_actions.delete(
            self.account, item, message, school=self.school, request=request._request
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class ReactionView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_VIEW

    @extend_schema(tags=TAGS["messages"], summary="React to a message", request=s.ReactSerializer)
    def post(self, request, conversation_id, message_id):
        item, _, message = _message(self, conversation_id, message_id)
        emoji = _query(s.ReactSerializer, request.data)["emoji"]
        return Response(
            {"emoji": chat_actions.react(self.account, item, message, emoji, school=self.school)}
        )


class ForwardView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_SEND

    @extend_schema(tags=TAGS["messages"], summary="Forward a message", request=s.ForwardSerializer)
    def post(self, request, conversation_id, message_id):
        _, _, message = _message(self, conversation_id, message_id)
        targets = [
            _membership(self, target)[0]
            for target in dict.fromkeys(_query(s.ForwardSerializer, request.data)["to"])
        ]
        sent = chat_actions.forward(self.account, message, targets, school=self.school)
        return Response({"sent": sent})


class ReportMessageView(SchoolViewMixin, APIView):
    """Report a message to the office (C1)."""

    permission_required = MESSAGES_VIEW

    @extend_schema(tags=TAGS["messages"], summary="Report a message", request=s.ReportSerializer)
    def post(self, request, conversation_id, message_id):
        item, _, message = _message(self, conversation_id, message_id)
        values = _query(s.ReportSerializer, request.data)
        chat_actions.report(
            self.account,
            item,
            message,
            reason=values["reason"],
            note=values["note"],
            school=self.school,
        )
        return Response({"reported": True}, status=status.HTTP_201_CREATED)


class ReportListView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_REVIEW

    @extend_schema(
        tags=TAGS["messages"],
        summary="Reported messages",
        parameters=[OpenApiParameter("status", enum=["open", "closed"])],
    )
    def get(self, request):
        queryset = MessageReport.objects.select_related(
            "reported_by__user", "reviewed_by__user", "message"
        )
        if request.query_params.get("status", "open") == "open":
            queryset = queryset.filter(status=MessageReport.Status.OPEN)
        else:
            queryset = queryset.exclude(status=MessageReport.Status.OPEN)
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([s.report_data(r) for r in page])


class ReportDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": MESSAGES_REVIEW, "PATCH": MESSAGES_REVIEW}

    def _report(self, report_id) -> MessageReport:
        found = (
            MessageReport.objects.select_related(
                "reported_by__user", "reviewed_by__user", "message", "conversation"
            )
            .filter(public_id=report_id)
            .first()
        )
        if found is None:
            raise NotFoundError("We couldn’t find that report.")
        return found

    @extend_schema(tags=TAGS["messages"], summary="A reported message, in context")
    def get(self, request, report_id):
        found = self._report(report_id)
        record_event(
            "communication.message_report_opened",
            actor=request.user,
            target=found,
            summary="Opened a reported chat message",
            request=request._request,
        )
        conversation = found.conversation
        where = ""
        if conversation is not None:
            where = (
                conversation.name
                if conversation.kind == Conversation.Kind.GROUP
                else " and ".join(p.account.user.full_name for p in chat.participants(conversation))
            )
        return Response(
            {
                **s.report_data(found),
                "conversation": where,
                "context": [
                    {
                        "id": str(m.public_id),
                        "sender": m.sender.user.full_name if m.sender_id else "",
                        "body": "This message was deleted" if m.deleted_at else m.body,
                        "system": m.is_system,
                        "reported": m.pk == found.message_id,
                        "created_at": m.created_at,
                        "has_file": m.attachment_id is not None,
                    }
                    for m in chat_actions.context(found)
                ],
            }
        )

    @extend_schema(tags=TAGS["messages"], summary="Review a report", request=s.ReviewSerializer)
    def patch(self, request, report_id):
        found = self._report(report_id)
        values = _query(s.ReviewSerializer, request.data)
        chat_actions.review(
            self.account,
            found,
            action=values["action"],
            note=values["note"],
            school=self.school,
            request=request._request,
        )
        return Response(s.report_data(self._report(report_id)))


class ChatPreferenceView(SchoolViewMixin, APIView):
    """My chat privacy and quiet hours (My profile, C1)."""

    permission_required = MESSAGES_VIEW

    @extend_schema(tags=TAGS["messages"], summary="My chat privacy and quiet hours")
    def get(self, request):
        return Response(chat_people.preference_data(chat_people.preference(self.account)))

    @extend_schema(
        tags=TAGS["messages"],
        summary="Change my chat privacy and quiet hours",
        request=s.ChatPreferenceSerializer,
    )
    def put(self, request):
        values = _query(s.ChatPreferenceSerializer, request.data)
        return Response(
            chat_people.preference_data(chat_people.save_preference(self.account, values))
        )


class ChatSettingsView(SchoolViewMixin, APIView):
    """The school's chat settings (Settings → Chat, C1). Everyone who chats reads the office
    hours; changing them is for admins."""

    permission_required = {"GET": MESSAGES_VIEW, "PUT": ("settings", "edit")}

    @extend_schema(tags=TAGS["messages"], summary="Chat settings")
    def get(self, request):
        return Response(chat_people.settings_data(ChatSettings.current()))

    @extend_schema(
        tags=TAGS["messages"], summary="Change the chat settings", request=s.ChatSettingsSerializer
    )
    def put(self, request):
        values = _query(s.ChatSettingsSerializer, request.data)
        before = chat_people.settings_data(ChatSettings.current())
        found = chat_people.save_settings(values)
        record_event(
            "communication.chat_settings_changed",
            actor=request.user,
            target=found,
            summary="Changed the chat settings",
            request=request._request,
            metadata={"before": before, "after": chat_people.settings_data(found)},
        )
        return Response(chat_people.settings_data(found))


class PeopleView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_SEND

    @extend_schema(
        tags=TAGS["messages"], summary="Add people to a group", request=s.PeopleSerializer
    )
    def post(self, request, conversation_id):
        item, _ = _membership(self, conversation_id)
        values = _query(s.PeopleSerializer, request.data)
        return Response({"added": chat.add_people(self.account, item, values["people"])})


class PersonView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_VIEW

    @extend_schema(tags=TAGS["messages"], summary="Remove someone (or leave)")
    def delete(self, request, conversation_id, account_id):
        item, _ = _membership(self, conversation_id)
        person = SchoolAccount.objects.select_related("user").filter(public_id=account_id).first()
        if person is None:
            raise NotFoundError("That person isn’t in this conversation.")
        chat.remove_person(self.account, item, person)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MessageAttachmentView(SchoolViewMixin, APIView):
    permission_required = MESSAGES_VIEW

    @extend_schema(
        tags=TAGS["messages"],
        summary="Download an attachment (size=thumb: a picture's small copy)",
        parameters=[OpenApiParameter("size", enum=["thumb"])],
        responses={(200, "application/octet-stream"): bytes},
    )
    def get(self, request, conversation_id, message_id):
        item, _ = _membership(self, conversation_id)
        message = (
            ChatMessage.objects.select_related("attachment")
            .filter(conversation=item, public_id=message_id, deleted_at__isnull=True)
            .first()
        )
        if message is None or message.attachment is None:
            raise NotFoundError("That attachment isn’t here.")
        attachment = message.attachment
        if request.query_params.get("size") == "thumb" and attachment.thumbnail:
            response = HttpResponse(bytes(attachment.thumbnail), content_type="image/jpeg")
            response["Cache-Control"] = "private, max-age=600"
            return set_download(response, f"{attachment.filename}.jpg", inline=True)
        response = HttpResponse(bytes(attachment.content), content_type=attachment.content_type)
        if attachment.content_type.startswith(("image/", "audio/")):
            # Shown or played in the chat: a short private cache, so scrolling doesn't fetch
            # it again (deleted messages stop being served at once).
            response["Cache-Control"] = "private, max-age=600"
            return set_download(response, attachment.filename, inline=True)
        return set_download(response, attachment.filename)
