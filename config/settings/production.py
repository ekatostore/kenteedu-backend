"""Render (and any other real deployment). Every secret must come from the environment."""

import os

from django.core.exceptions import ImproperlyConfigured

from .base import *

DEBUG = False

_unset = sorted(name for name, value in os.environ.items() if value.strip() == "CHANGE_ME")
if _unset:
    raise ImproperlyConfigured(
        "Replace CHANGE_ME in these environment variables (Render → Env Groups → api-shared): "
        + ", ".join(_unset)
    )

# Render sets RENDER_EXTERNAL_HOSTNAME (e.g. school-platform-api.onrender.com).
_render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if _render_host:
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, _render_host]
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("Set ALLOWED_HOSTS, e.g. api.yourdomain.com")

# Sessions, reset links, sign-in codes and signed tickets all rest on SECRET_KEY.
# (Render's generated value is 256 random bits, 44 characters.)
if len(SECRET_KEY) < 32 or SECRET_KEY.startswith(("dev-only", "test-only", "django-insecure")):
    raise ImproperlyConfigured(
        "Set SECRET_KEY to a long random value (32+ characters): "
        'python -c "import secrets; print(secrets.token_urlsafe(64))"'
    )
if len(FIELD_ENCRYPTION_KEY) < 32:
    raise ImproperlyConfigured("Set FIELD_ENCRYPTION_KEY to a long random value (32+ characters).")
if "localhost" in CONSOLE_URL:
    raise ImproperlyConfigured("Set CONSOLE_URL, e.g. https://console.yourdomain.com")

if CELERY_TASK_ALWAYS_EAGER:
    raise ImproperlyConfigured("CELERY_TASK_ALWAYS_EAGER must be off in production.")
if not REDIS_URL:
    raise ImproperlyConfigured("Set REDIS_URL (the Render Key Value internal URL).")

# Backups: off, or an S3-compatible bucket. A folder on a Render server disappears on
# every deploy, so "file" isn't allowed here.
if BACKUP_STORAGE not in ("", "s3"):
    raise ImproperlyConfigured('BACKUP_STORAGE must be "s3" (or empty to turn backups off).')
if BACKUP_STORAGE == "s3":
    if not (BACKUP_S3_BUCKET and BACKUP_S3_ACCESS_KEY_ID and BACKUP_S3_SECRET_ACCESS_KEY):
        raise ImproperlyConfigured(
            "Set BACKUP_S3_BUCKET, BACKUP_S3_ACCESS_KEY_ID and BACKUP_S3_SECRET_ACCESS_KEY."
        )
    if len(BACKUP_ENCRYPTION_KEY) < 32:
        raise ImproperlyConfigured("Set BACKUP_ENCRYPTION_KEY to a long random value (32+).")

# Documents: off, or a private S3-compatible bucket (not the backups bucket).
if DOCUMENTS_STORAGE not in ("", "s3"):
    raise ImproperlyConfigured('DOCUMENTS_STORAGE must be "s3" (or empty to turn uploads off).')
if DOCUMENTS_STORAGE == "s3":
    if not (DOCUMENTS_S3_BUCKET and DOCUMENTS_S3_ACCESS_KEY_ID and DOCUMENTS_S3_SECRET_ACCESS_KEY):
        raise ImproperlyConfigured(
            "Set DOCUMENTS_S3_BUCKET (and the R2 keys, or the backup keys are used)."
        )
    if DOCUMENTS_S3_BUCKET == BACKUP_S3_BUCKET:
        raise ImproperlyConfigured("Keep documents in their own bucket, not the backups one.")

# Newsletters: from their own sending subdomain, never the transactional one.
if NEWSLETTER_FROM_EMAIL:
    from email.utils import parseaddr as _parseaddr

    _news = _parseaddr(NEWSLETTER_FROM_EMAIL)[1].rpartition("@")[2].lower()
    _main = _parseaddr(DEFAULT_FROM_EMAIL)[1].rpartition("@")[2].lower()
    if not _news or _news == _main:
        raise ImproperlyConfigured(
            "Send newsletters from their own subdomain (NEWSLETTER_FROM_EMAIL, e.g. "
            "news@news.yourdomain.com), not DEFAULT_FROM_EMAIL's domain."
        )

# School app requests arrive through its /api proxy, with the school's address in
# X-Forwarded-Host. A forged header only changes which school's sign-in a request reaches:
# sessions and data are per school database, and browsers keep cookies per address.
USE_X_FORWARDED_HOST = env_bool("USE_X_FORWARDED_HOST", True)
# Every school address (northbridge.yourdomain.com, ...) is a valid host.
if TENANT_ROOT_DOMAIN and f".{TENANT_ROOT_DOMAIN}" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, f".{TENANT_ROOT_DOMAIN}"]

# HTTPS everywhere. Render terminates TLS and forwards the original scheme.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
# Render's health checks call the service directly over HTTP.
SECURE_REDIRECT_EXEMPT = [r"^api/health/"]
SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 31_536_000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", True)
# Joining the browsers' HSTS preload list is hard to undo: decide that once the domain is final.
SILENCED_SYSTEM_CHECKS = ["security.W021"]
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

MIDDLEWARE = [
    *MIDDLEWARE[:1],
    "whitenoise.middleware.WhiteNoiseMiddleware",  # right after SecurityMiddleware
    *MIDDLEWARE[1:],
]

STORAGES = {
    **STORAGES,
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Real providers by default: Arkesel for SMS, Resend for email.
SMS_BACKEND = env_str("SMS_BACKEND", "apps.messaging.sms.arkesel.ArkeselSmsBackend")
MAILERS = {
    "default": {"BACKEND": env_str("EMAIL_BACKEND", "anymail.backends.resend.EmailBackend")},
}

if SMS_BACKEND.endswith("ArkeselSmsBackend") and not (ARKESEL_API_KEY and ARKESEL_SENDER_ID):
    raise ImproperlyConfigured("Set ARKESEL_API_KEY and ARKESEL_SENDER_ID.")
if (
    MAILERS["default"]["BACKEND"].startswith("anymail.backends.resend")
    and not ANYMAIL["RESEND_API_KEY"]
):
    raise ImproperlyConfigured("Set RESEND_API_KEY.")
if PAYMENTS_GATEWAY == "fake":
    raise ImproperlyConfigured("PAYMENTS_GATEWAY=fake is for local development only.")
if PAYMENTS_GATEWAY == "paystack" and not PAYSTACK_SECRET_KEY:
    raise ImproperlyConfigured("Set PAYSTACK_SECRET_KEY (or PAYMENTS_GATEWAY= to turn it off).")
if "localhost" in DEFAULT_FROM_EMAIL:
    raise ImproperlyConfigured("Set DEFAULT_FROM_EMAIL to an address on your Resend domain.")
