"""Automated tests (pytest). Nothing leaves the machine: SMS and email are kept in memory."""

import os

os.environ.setdefault("SECRET_KEY", "test-only-insecure-key")
os.environ.setdefault("FIELD_ENCRYPTION_KEY", "test-only-field-encryption-key")
os.environ.setdefault("BACKUP_ENCRYPTION_KEY", "test-only-backup-encryption-key-0123456789")

from .base import *

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", ".localhost", "api.example.test", ".example.test"]

TENANT_ROOT_DOMAIN = "example.test"
SCHOOL_URL_TEMPLATE = "https://{slug}.example.test"
SITE_URL = "https://www.example.test"
API_PUBLIC_URL = "https://api.example.test"
PRODUCT_NAME = "KenteEdu"
CONSOLE_URL = "https://console.example.test"

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast, tests only
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}
SMS_BACKEND = "apps.messaging.sms.memory.MemorySmsBackend"
DEFAULT_FROM_EMAIL = "KenteEdu <onboarding@example.test>"
NEWSLETTER_FROM_EMAIL = "news@news.example.test"
RESEND_WEBHOOK_SECRET = "whsec_dGVzdC1zZWNyZXQtZm9yLW5ld3NsZXR0ZXJzLTEyMzQ="
NEWSLETTER_BATCH_PAUSE_MS = 0
ONBOARDING_ALERT_EMAILS = ["team@example.test"]
CONTACT_ALERT_EMAILS = ["support@example.test"]
SUPPORT_PHONE = ""
SUPPORT_EMAIL = "help@example.test"

# Backups in a temp folder (tests that make backups point it at their own tmp_path).
import tempfile

BACKUP_STORAGE = "file"
BACKUP_DIR = os.path.join(tempfile.gettempdir(), "kenteedu-test-backups")

# Paystack is played by apps.billing.paystack.FakeGateway (tests decide what happens).
PAYMENTS_GATEWAY = "fake"
PAYMENTS_FAKE_AUTOPAY = False
PAYSTACK_SECRET_KEY = "sk_test_kenteedu_fake"
PAYSTACK_PUBLIC_KEY = "pk_test_kenteedu_fake"

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

REST_FRAMEWORK["NUM_PROXIES"] = None
API_DOCS_ENABLED = True

# A school database for the school API tests (apps/access/tests). The school whose id is
# TEST_SCHOOL_PK uses it, because its connection alias (school_<id>) is already here. pytest
# creates and migrates it like the main test database, and rolls it back after each test.
TEST_SCHOOL_PK = 9001
_TEST_SCHOOL_ALIAS = f"school_{TEST_SCHOOL_PK}"
DATABASES[_TEST_SCHOOL_ALIAS] = {
    **DATABASES["default"],
    "NAME": f"{DATABASES['default']['NAME']}_school",
    "TEST": {"NAME": f"test_{DATABASES['default']['NAME']}_school", "SERIALIZE": False},
}

CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
