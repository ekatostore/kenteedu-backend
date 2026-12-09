import uuid

from django.conf import settings
from django.db import models

from apps.core.models import BaseModel, TimeStampedModel

from . import rules


class MessageTemplate(BaseModel):
    key = models.CharField(max_length=40, blank=True, db_index=True)
    name = models.CharField(max_length=80)
    sms_text = models.TextField(blank=True)
    email_subject = models.CharField(max_length=150, blank=True)
    email_text = models.TextField(blank=True)
    app_text = models.CharField(max_length=300, blank=True)
    channels = models.JSONField(default=list)
    auto = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def trigger(self):
        return rules.TRIGGERS.get(self.key)


class Attachment(TimeStampedModel):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=60)
    size = models.PositiveIntegerField()
    content = models.BinaryField()
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    thumbnail = models.BinaryField(null=True, blank=True)
    duration = models.PositiveSmallIntegerField(null=True, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )


class Announcement(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SCHEDULED = "scheduled", "Scheduled"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"

    title = models.CharField(max_length=150)
    body = models.TextField(max_length=2000)
    audience = models.CharField(
        max_length=10, choices=list(rules.AUDIENCES.items()), default="everyone"
    )
    classes = models.ManyToManyField(
        "academics.SchoolClass", blank=True, related_name="announcements"
    )
    students = models.ManyToManyField("people.Student", blank=True, related_name="+")
    campus = models.ForeignKey(
        "campuses.Campus", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    include_parents = models.BooleanField(default=True)
    include_class_teachers = models.BooleanField(default=True)
    channels = models.JSONField(default=list)
    attachment = models.ForeignKey(
        Attachment, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    pinned = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    author_label = models.CharField(max_length=80, blank=True)
    sms_parts = models.PositiveSmallIntegerField(default=0)
    totals = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-pinned", "-sent_at", "-created_at"]
        indexes = [models.Index(fields=["status", "scheduled_for"])]

    def __str__(self) -> str:
        return self.title


class AnnouncementRecipient(TimeStampedModel):
    announcement = models.ForeignKey(
        Announcement, on_delete=models.CASCADE, related_name="recipients"
    )
    account = models.ForeignKey(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="announcements",
    )
    kind = models.CharField(max_length=8)
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=16, blank=True)
    email = models.EmailField(blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["announcement", "account"])]


class Conversation(BaseModel):
    class Kind(models.TextChoices):
        DIRECT = "direct", "Direct message"
        GROUP = "group", "Group chat"

    class Status(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REQUEST = "request", "Message request"
        DECLINED = "declined", "Declined"

    kind = models.CharField(max_length=6, choices=Kind.choices)
    name = models.CharField(max_length=80, blank=True)
    admins_only = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        "access.SchoolAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)
    pair_key = models.CharField(max_length=40, blank=True, db_index=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACCEPTED)
    requested_by = models.ForeignKey(
        "access.SchoolAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    pinned_message = models.ForeignKey(
        "ChatMessage", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-last_message_at"]


class Participant(TimeStampedModel):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="participants"
    )
    account = models.ForeignKey(
        "access.SchoolAccount", on_delete=models.CASCADE, related_name="conversations"
    )
    is_admin = models.BooleanField(default=False)
    last_read_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    muted_until = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)
    wallpaper = models.CharField(max_length=12, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "account"], name="communication_participant_once"
            ),
        ]


class ChatMessage(TimeStampedModel):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.ForeignKey(
        "access.SchoolAccount", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    body = models.TextField(max_length=4000, blank=True)
    attachment = models.ForeignKey(
        Attachment, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    is_system = models.BooleanField(default=False)
    reply_to = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    forwarded = models.BooleanField(default=False)
    mentions = models.JSONField(default=list, blank=True)
    client_id = models.UUIDField(null=True, blank=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        "access.SchoolAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    link_preview = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["conversation", "created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["sender", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="communication_message_client_id_once",
            ),
        ]


class MessageReaction(TimeStampedModel):
    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="reactions")
    account = models.ForeignKey("access.SchoolAccount", on_delete=models.CASCADE, related_name="+")
    emoji = models.CharField(max_length=8)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "account"], name="communication_reaction_once"
            ),
        ]


class MessageReport(TimeStampedModel):
    class Reason(models.TextChoices):
        BULLYING = "bullying", "Bullying or harassment"
        INAPPROPRIATE = "inappropriate", "Inappropriate content"
        SAFETY = "safety", "A child's safety"
        SPAM = "spam", "Spam or scam"
        OTHER = "other", "Something else"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DISMISSED = "dismissed", "No action needed"
        REMOVED = "removed", "Message removed"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    message = models.ForeignKey(
        ChatMessage, null=True, on_delete=models.SET_NULL, related_name="reports"
    )
    conversation = models.ForeignKey(
        Conversation, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    reported_by = models.ForeignKey(
        "access.SchoolAccount", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    reason = models.CharField(max_length=14, choices=Reason.choices)
    note = models.CharField(max_length=500, blank=True)
    body = models.TextField(blank=True)
    sender_name = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    reviewed_by = models.ForeignKey(
        "access.SchoolAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]


class ChatPreference(TimeStampedModel):
    account = models.OneToOneField(
        "access.SchoolAccount", on_delete=models.CASCADE, related_name="chat_preference"
    )
    read_receipts = models.BooleanField(default=True)
    last_seen = models.BooleanField(default=True)
    quiet_hours = models.BooleanField(default=True)
    quiet_start = models.TimeField(default=rules.QUIET_START)
    quiet_end = models.TimeField(default=rules.QUIET_END)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    wallpaper = models.CharField(max_length=12, blank=True)
    wallpaper_dim = models.PositiveSmallIntegerField(default=0)


class ChatWallpaperPhoto(TimeStampedModel):
    account = models.OneToOneField(
        "access.SchoolAccount", on_delete=models.CASCADE, related_name="chat_wallpaper_photo"
    )
    content = models.BinaryField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()


class ChatSettings(TimeStampedModel):
    retention_days = models.PositiveIntegerField(default=rules.RETENTION_DAYS)
    office_hours = models.CharField(max_length=300, blank=True)
    link_previews = models.BooleanField(default=True)
    default_wallpaper = models.CharField(max_length=12, default=rules.DEFAULT_WALLPAPER)

    @classmethod
    def current(cls) -> "ChatSettings":
        return cls.objects.order_by("pk").first() or cls.objects.create()


class PushSubscription(TimeStampedModel):
    account = models.ForeignKey(
        "access.SchoolAccount", on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    device = models.ForeignKey(
        "access.DeviceSession", on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=120)
    auth = models.CharField(max_length=40)
    label = models.CharField(max_length=80, blank=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    failures = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["account"])]

    def __str__(self) -> str:
        return f"{self.account_id} · {self.label or self.endpoint[:40]}"
