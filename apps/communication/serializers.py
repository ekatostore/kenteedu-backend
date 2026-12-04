from rest_framework import serializers

from apps.academics.models import SchoolClass
from apps.access.models import SchoolAccount
from apps.access.serializers import initials
from apps.campuses.models import Campus
from apps.people.models import Student

from . import rules
from .models import Announcement, Attachment, MessageReport, MessageTemplate


class PublicId(serializers.SlugRelatedField):
    def __init__(self, queryset, **kwargs):
        super().__init__(slug_field="public_id", queryset=queryset, **kwargs)


def person(account: SchoolAccount | None, *, describe=None) -> dict | None:
    if account is None:
        return None
    name = account.user.full_name
    data = {
        "id": str(account.public_id),
        "full_name": name,
        "initials": initials(name),
        "kind": account.role.kind,
    }
    if describe is not None:
        data["description"] = describe(account)
    return data


def attachment_data(attachment: Attachment | None) -> dict | None:
    if attachment is None:
        return None
    return {
        "id": str(attachment.public_id),
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size": attachment.size,
        # C1: pictures show in the chat; voice notes play there.
        "width": attachment.width,
        "height": attachment.height,
        "duration": attachment.duration,
    }


# --- notifications ------------------------------------------------------------------------------


def notification_data(n) -> dict:
    return {
        "id": str(n.public_id),
        "event": n.event,
        "category": n.category,
        "title": n.title,
        "body": n.body,
        "link": n.link,
        "action_label": n.action_label,
        "created_at": n.created_at,
        "read": n.read_at is not None,
    }


class PreferenceSerializer(serializers.Serializer):
    event = serializers.CharField()
    in_app = serializers.BooleanField()
    sms = serializers.BooleanField()
    email = serializers.BooleanField()
    push = serializers.BooleanField(required=False, allow_null=True, default=None)


class PreferencesSerializer(serializers.Serializer):
    preferences = PreferenceSerializer(many=True)


class PushSubscriptionKeysSerializer(serializers.Serializer):
    p256dh = serializers.CharField(max_length=120)
    auth = serializers.CharField(max_length=40)


class PushSubscribeSerializer(serializers.Serializer):
    """What the browser's PushSubscription.toJSON() gives."""

    endpoint = serializers.CharField(max_length=1000)
    keys = PushSubscriptionKeysSerializer()


class PushEndpointSerializer(serializers.Serializer):
    endpoint = serializers.CharField(max_length=1000, required=False, allow_blank=True)


# --- templates ----------------------------------------------------------------------------------


def template_data(t: MessageTemplate, *, full: bool = True) -> dict:
    trigger = t.trigger
    data = {
        "id": str(t.public_id),
        "key": t.key,
        "name": t.name,
        "channels": t.channels,
        "auto": t.auto,
        "system": bool(t.key),
        "sent_when": trigger.sent_when if trigger else "Sent by hand (from an announcement)",
    }
    if full:
        allowed = trigger.placeholders if trigger else rules.MANUAL_PLACEHOLDERS
        data.update(
            {
                "sms_text": t.sms_text,
                "email_subject": t.email_subject,
                "email_text": t.email_text,
                "app_text": t.app_text,
                "placeholders": list(allowed),
                "sms_info": rules.sms_info(rules.preview(t.sms_text)),
                "preview": {
                    "sms": rules.preview(t.sms_text),
                    "email_subject": rules.preview(t.email_subject),
                    "email_text": rules.preview(t.email_text),
                    "app": rules.preview(t.app_text),
                },
            }
        )
    return data


class TemplateInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    sms_text = serializers.CharField(max_length=918, required=False, allow_blank=True)
    email_subject = serializers.CharField(max_length=150, required=False, allow_blank=True)
    email_text = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    app_text = serializers.CharField(max_length=300, required=False, allow_blank=True)
    channels = serializers.ListField(
        child=serializers.ChoiceField(list(rules.CHANNELS)), required=False
    )
    auto = serializers.BooleanField(required=False)


class TemplateUpdateSerializer(TemplateInputSerializer):
    name = serializers.CharField(max_length=80, required=False)


class PreviewSerializer(serializers.Serializer):
    text = serializers.CharField(allow_blank=True, max_length=5000)


class TestSendSerializer(serializers.Serializer):
    channel = serializers.ChoiceField(["sms", "email"])


# --- announcements ------------------------------------------------------------------------------


class AnnouncementInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=150)
    body = serializers.CharField(max_length=2000)
    audience = serializers.ChoiceField(list(rules.AUDIENCES), default="everyone")
    classes = serializers.ListField(child=PublicId(SchoolClass.objects.all()), required=False)
    students = serializers.ListField(
        child=PublicId(Student.objects.all()), required=False, max_length=500
    )
    include_parents = serializers.BooleanField(default=True)
    include_class_teachers = serializers.BooleanField(default=True)
    channels = serializers.ListField(
        child=serializers.ChoiceField(list(rules.CHANNELS)), default=["app"]
    )
    attachment = PublicId(Attachment.objects.all(), required=False, allow_null=True)
    campus = PublicId(Campus.objects.all(), required=False, allow_null=True)
    pinned = serializers.BooleanField(default=False)
    delivery = serializers.ChoiceField(["draft", "now", "schedule"], default="draft")
    scheduled_for = serializers.DateTimeField(required=False, allow_null=True)


class AnnouncementUpdateSerializer(AnnouncementInputSerializer):
    title = serializers.CharField(max_length=150, required=False)
    body = serializers.CharField(max_length=2000, required=False)
    audience = serializers.ChoiceField(list(rules.AUDIENCES), required=False)
    include_parents = serializers.BooleanField(required=False)
    include_class_teachers = serializers.BooleanField(required=False)
    channels = serializers.ListField(
        child=serializers.ChoiceField(list(rules.CHANNELS)), required=False
    )
    pinned = serializers.BooleanField(required=False)


class EstimateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    body = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    audience = serializers.ChoiceField(list(rules.AUDIENCES), default="everyone")
    classes = serializers.ListField(child=PublicId(SchoolClass.objects.all()), required=False)
    students = serializers.ListField(
        child=PublicId(Student.objects.all()), required=False, max_length=500
    )
    include_parents = serializers.BooleanField(default=True)
    include_class_teachers = serializers.BooleanField(default=True)
    campus = PublicId(Campus.objects.all(), required=False, allow_null=True)


def announcement_data(a: Announcement, *, tags, read: bool, stats: bool) -> dict:
    data = {
        "id": str(a.public_id),
        "title": a.title,
        "body": a.body,
        "author": {
            "full_name": a.author.full_name if a.author else "",
            "initials": initials(a.author.full_name) if a.author else "",
            "label": a.author_label,
        },
        "audience": a.audience,
        "audience_tags": tags,
        "classes": [{"id": str(c.public_id), "name": c.name} for c in a.classes.all()],
        "students": [{"id": str(p.public_id), "name": p.short_name} for p in a.students.all()],
        "include_parents": a.include_parents,
        "include_class_teachers": a.include_class_teachers,
        "campus": ({"id": str(a.campus.public_id), "name": a.campus.name} if a.campus_id else None),
        "channels": a.channels,
        "pinned": a.pinned,
        "status": a.status,
        "scheduled_for": a.scheduled_for,
        "sent_at": a.sent_at,
        "attachment": attachment_data(a.attachment),
        "read": read,
    }
    if stats:
        data["reach"] = {
            "read": getattr(a, "read", None),
            "of": getattr(a, "reached", None),
            **(a.totals or {}),
        }
    return data


# --- chat ---------------------------------------------------------------------------------------


class NewConversationSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(["direct", "group"])
    to = PublicId(
        SchoolAccount.objects.all(), required=False, help_text="Direct message: the other person"
    )
    name = serializers.CharField(max_length=80, required=False, allow_blank=True)
    members = serializers.ListField(
        child=PublicId(SchoolAccount.objects.all()), required=False, max_length=500
    )
    text = serializers.CharField(max_length=4000, required=False, allow_blank=True)
    admins_only = serializers.BooleanField(default=False)


class GroupUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False, allow_blank=False)
    admins_only = serializers.BooleanField(required=False)


class SendSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=4000, required=False, allow_blank=True, default="")
    attachment = PublicId(Attachment.objects.all(), required=False, allow_null=True)
    reply_to = serializers.UUIDField(required=False, allow_null=True)
    mentions = serializers.ListField(
        child=PublicId(SchoolAccount.objects.all()), required=False, max_length=50
    )
    # The app's own id for the message: sending again with it doesn't post twice (C1).
    client_id = serializers.UUIDField(required=False, allow_null=True)


class EditSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=4000, allow_blank=True)


class ReactSerializer(serializers.Serializer):
    emoji = serializers.ChoiceField(list(rules.REACTIONS))


class PinSerializer(serializers.Serializer):
    message = serializers.UUIDField(allow_null=True)


class ForwardSerializer(serializers.Serializer):
    to = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False, max_length=rules.FORWARD_MAX
    )


class ReportSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(list(MessageReport.Reason.values))
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class ReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(["dismiss", "remove"])
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class ConversationSettingsSerializer(serializers.Serializer):
    mute = serializers.ChoiceField([*rules.MUTE_FOR, "off"], required=False)
    archived = serializers.BooleanField(required=False)


class RequestAnswerSerializer(serializers.Serializer):
    accept = serializers.BooleanField()


class ChatPreferenceSerializer(serializers.Serializer):
    read_receipts = serializers.BooleanField(required=False)
    last_seen = serializers.BooleanField(required=False)
    quiet_hours = serializers.BooleanField(required=False)
    quiet_start = serializers.TimeField(required=False, input_formats=["%H:%M", "%H:%M:%S"])
    quiet_end = serializers.TimeField(required=False, input_formats=["%H:%M", "%H:%M:%S"])


class ChatSettingsSerializer(serializers.Serializer):
    retention_days = serializers.ChoiceField(list(rules.RETENTION_CHOICES), required=False)
    office_hours = serializers.CharField(max_length=300, required=False, allow_blank=True)
    link_previews = serializers.BooleanField(required=False)


class PeopleSerializer(serializers.Serializer):
    people = serializers.ListField(
        child=PublicId(SchoolAccount.objects.all()), allow_empty=False, max_length=500
    )


def _reply_data(m) -> dict | None:
    reply = m.reply_to
    if reply is None:
        return None
    kind = reply.attachment.content_type if reply.attachment_id else ""
    return {
        "id": str(reply.public_id),
        "sender": reply.sender.user.full_name if reply.sender_id else "",
        "body": "" if reply.deleted_at else rules.snippet(reply.body, 120),
        "content_type": kind,
        "deleted": reply.deleted_at is not None,
    }


def message_data(m, *, me, receipt=None, names=None, reactions=None, can_delete=False) -> dict:
    """names: public id → full name, for the people @mentioned."""
    deleted = m.deleted_at is not None
    names = names or {}
    return {
        "id": str(m.public_id),
        "body": m.body,
        "sender": person(m.sender) if m.sender_id else None,
        "mine": m.sender_id == me.pk,
        "system": m.is_system,
        "attachment": attachment_data(m.attachment),
        "created_at": m.created_at,
        "client_id": str(m.client_id) if m.client_id else None,
        "reply_to": None if deleted else _reply_data(m),
        "forwarded": m.forwarded,
        "mentions": [{"id": i, "full_name": names[i]} for i in (m.mentions or []) if i in names],
        "edited": m.edited_at is not None,
        "deleted": deleted,
        "reactions": reactions or [],
        "link_preview": m.link_preview or None,
        "receipt": receipt,
        "can_delete": can_delete,
    }


def report_data(r) -> dict:
    data = {
        "id": str(r.public_id),
        "reason": r.reason,
        "reason_label": r.get_reason_display(),
        "note": r.note,
        "body": r.body,
        "sender_name": r.sender_name,
        "reported_by": r.reported_by.user.full_name if r.reported_by_id else "",
        "status": r.status,
        "status_label": r.get_status_display(),
        "created_at": r.created_at,
        "reviewed_by": r.reviewed_by.user.full_name if r.reviewed_by_id else "",
        "reviewed_at": r.reviewed_at,
        "review_note": r.review_note,
        "message_deleted": r.message_id is None or r.message.deleted_at is not None,
    }
    return data
