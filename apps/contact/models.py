"""Messages from the website's Contact page."""

from django.db import models

from apps.core.models import BaseModel

from .options import TOPICS


class ContactMessage(BaseModel):
    class Status(models.TextChoices):
        NEW = "new", "New"
        REPLIED = "replied", "Replied"
        CLOSED = "closed", "Closed"

    class ReplyChannel(models.TextChoices):
        EMAIL = "email", "Email"
        PHONE = "phone", "Phone"

    reference = models.CharField(max_length=20, unique=True, editable=False)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.NEW, db_index=True
    )
    full_name = models.CharField(max_length=120)
    reply_channel = models.CharField(max_length=10, choices=ReplyChannel.choices)
    # A lowercase email address, or a phone number in E.164 (+233...).
    reply_to = models.CharField(max_length=254)
    school_name = models.CharField(max_length=160, blank=True)
    topic = models.CharField(max_length=20, choices=TOPICS)
    message = models.TextField(max_length=2000)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} · {self.full_name}"
