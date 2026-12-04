"""Settings shared by every environment.

Environment-specific files (development, test, production) import everything from here and
override what differs. Values that change between machines or contain secrets are read from
environment variables; locally they come from the .env file (see .env.example).
"""

from pathlib import Path

import dj_database_url
from celery.schedules import crontab
from dotenv import load_dotenv

from config.env import env_bool, env_int, env_list, env_str

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Real environment variables always win over the .env file.
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = env_str("SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS: list[str] = env_list("ALLOWED_HOSTS")

# ---------------------------------------------------------------------------
# Product
# ---------------------------------------------------------------------------

# Working name — not final. Used in emails, SMS and the API docs.
PRODUCT_NAME = env_str("PRODUCT_NAME", "KenteEdu")
# Public marketing site, for links in emails (privacy notice, pricing, ...).
SITE_URL = env_str("SITE_URL", "http://localhost:3000").rstrip("/")
# This API's own public address, for links to the admin in team emails.
API_PUBLIC_URL = env_str("API_PUBLIC_URL", "http://localhost:8000").rstrip("/")
# Schools live at <slug>.<TENANT_ROOT_DOMAIN>. Keep in step with the frontend's
# NEXT_PUBLIC_TENANT_ROOT_DOMAIN (without the port).
TENANT_ROOT_DOMAIN = env_str("TENANT_ROOT_DOMAIN", "localhost").lower()
# Shown as "v2026.11.2" next to each school's schema (display only; see apps/tenancy/schema.py).
APP_RELEASE = env_str("APP_RELEASE", "") or env_str("RENDER_GIT_COMMIT", "dev")[:12]
DEFAULT_DATABASE_REGION = env_str("DEFAULT_DATABASE_REGION", "Frankfurt")
# School database connections: close after each request by default, so the total stays
# under the server's limit as schools grow.
TENANT_DB_CONN_MAX_AGE = env_int("TENANT_DB_CONN_MAX_AGE", 0)
SCHOOL_LOOKUP_CACHE_SECONDS = env_int("SCHOOL_LOOKUP_CACHE_SECONDS", 60)
# A school's own address, for links in its emails. {slug} is replaced.
SCHOOL_URL_TEMPLATE = env_str("SCHOOL_URL_TEMPLATE", "https://{slug}." + TENANT_ROOT_DOMAIN)

# Shown in emails when set ("Prefer to talk? Call ..."). SUPPORT_EMAIL is also the
# Reply-To on emails to schools, so replies reach a monitored inbox.
SUPPORT_PHONE = env_str("SUPPORT_PHONE", "")
SUPPORT_EMAIL = env_str("SUPPORT_EMAIL", "")
ADMIN_URL = env_str("ADMIN_URL", "admin/")
# The Django admin signs in with a password alone (no authenticator code, no lockout), so it
# is off unless asked for: on locally, off in production. To use it in production, set
# DJANGO_ADMIN_ENABLED=true and ADMIN_URL to a path nobody would guess, then turn it off again.
DJANGO_ADMIN_ENABLED = env_bool("DJANGO_ADMIN_ENABLED", False)
# The platform console (a separate frontend), for links in invitation emails.
CONSOLE_URL = env_str("CONSOLE_URL", "http://localhost:3001").rstrip("/")
# Console sessions end this many hours after signing in.
CONSOLE_SESSION_HOURS = env_int("CONSOLE_SESSION_HOURS", 8)

# Encrypts secrets stored in the database (authenticator secrets). Any long random string.
# To rotate: put the new key here and the old one in FIELD_ENCRYPTION_OLD_KEYS.
FIELD_ENCRYPTION_KEY = env_str("FIELD_ENCRYPTION_KEY", "")
FIELD_ENCRYPTION_OLD_KEYS = env_list("FIELD_ENCRYPTION_OLD_KEYS")

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
# Databases: one platform database ("default") plus one database per school (added in
# Phase 3). apps.tenancy.router decides where each app's tables live:
#   - PLATFORM_APP_LABELS: only in the platform database (schools, plans, join requests...)
#   - TENANT_APP_LABELS:   only in school databases (students, classes, ...)
#   - everything else listed in SHARED_APP_LABELS: in both (users, audit log, message log...)

DJANGO_APPS = [
    "daphne",  # first: `runserver` then serves WebSockets too (live chat), on Windows as well
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "anymail",
    "channels",
]

LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.tenancy",
    "apps.audit",
    "apps.messaging",
    "apps.notifications",
    "apps.onboarding",
    "apps.contact",
    "apps.console",
    "apps.school",
    "apps.access",
    "apps.academics",
    "apps.people",
    "apps.timetable",
    "apps.attendance",
    "apps.exams",
    "apps.lesson_notes",
    "apps.discipline",
    "apps.health",
    "apps.library",
    "apps.transport",
    "apps.hostel",
    "apps.inventory",
    "apps.documents",
    "apps.campuses",
    "apps.live",
    "apps.newsletters",
    "apps.support",
    "apps.communication",
    "apps.fees",
    "apps.backups",
    "apps.dashboards",
    "apps.reports",
    "apps.billing",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

SHARED_APP_LABELS = {
    "contenttypes",
    "auth",
    "sessions",
    "accounts",
    "core",
    "audit",
    "messaging",
    "notifications",
    "newsletters",  # a school's to its families; KenteEdu's (platform) to school admins
}
PLATFORM_APP_LABELS = {
    "admin",
    "tenancy",
    "onboarding",
    "contact",
    "console",
    "backups",
    "billing",
    "support",
}
TENANT_APP_LABELS = {
    "school",
    "access",
    "academics",
    "people",
    "timetable",
    "attendance",
    "exams",
    "lesson_notes",
    "discipline",
    "health",
    "library",
    "transport",
    "hostel",
    "inventory",
    "documents",
    "campuses",
    "communication",
    "fees",
    "reports",
}

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # (production adds WhiteNoise here, to serve the admin's CSS and JavaScript)
    # no-store and a locked-down CSP on API answers (apps/core/middleware.py)
    "apps.core.middleware.ApiHeadersMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    # Before sessions and auth: from Phase 4 a school's sessions and users live in its own
    # database, so the school must be known first.
    "apps.tenancy.middleware.TenantMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

DATABASES = {
    "default": dj_database_url.config(
        env="DATABASE_URL",
        default="postgres://postgres:postgres@localhost:5432/school_platform",
        conn_max_age=env_int("DB_CONN_MAX_AGE", 60),
        conn_health_checks=True,
    ),
}
DATABASE_ROUTERS = ["apps.tenancy.router.TenantRouter"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Users and passwords
# ---------------------------------------------------------------------------

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Language and time
# ---------------------------------------------------------------------------

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Accra"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static files (admin CSS/JS)
# ---------------------------------------------------------------------------

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# ---------------------------------------------------------------------------
# Cache (rate limits) and background jobs
# ---------------------------------------------------------------------------

REDIS_URL = env_str("REDIS_URL", "")

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "api",
        }
    }
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

CELERY_BROKER_URL = env_str("CELERY_BROKER_URL", REDIS_URL or "redis://localhost:6379/0")
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# JSON only: a worker never unpickles what it reads from the queue.
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
# No result backend: tasks record their outcome in the database (e.g. the message log).
CELERY_TASK_IGNORE_RESULT = True
# Run tasks inside the web request instead of sending them to a worker. Development
# turns this on so you don't need Redis or a worker; production must leave it off.
CELERY_TASK_ALWAYS_EAGER = env_bool("CELERY_TASK_ALWAYS_EAGER", False)
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SOFT_TIME_LIMIT = 100
CELERY_TASK_TIME_LIMIT = 120
CELERY_TIMEZONE = TIME_ZONE
# Celery beat (run with the worker: `celery -A config worker --beat`): only one process may
# run beat, or jobs run twice.
# ---------------------------------------------------------------------------
# Backups (Phase 11): encrypted copies of every school database and the platform database,
# in an S3-compatible bucket (Cloudflare R2 recommended). See docs/phase-11-backups.md.
# ---------------------------------------------------------------------------

# "" = off (Render's point-in-time recovery only), "file" = a folder (local only), "s3".
BACKUP_STORAGE = env_str("BACKUP_STORAGE", "")
BACKUP_DIR = env_str("BACKUP_DIR", str(BASE_DIR / "backups"))
BACKUP_S3_BUCKET = env_str("BACKUP_S3_BUCKET", "")
# R2: https://<account id>.r2.cloudflarestorage.com · AWS S3: leave empty
BACKUP_S3_ENDPOINT_URL = env_str("BACKUP_S3_ENDPOINT_URL", "")
BACKUP_S3_REGION = env_str("BACKUP_S3_REGION", "auto")
BACKUP_S3_ACCESS_KEY_ID = env_str("BACKUP_S3_ACCESS_KEY_ID", "")
BACKUP_S3_SECRET_ACCESS_KEY = env_str("BACKUP_S3_SECRET_ACCESS_KEY", "")
# Encrypts every backup. Keep a copy in your password manager: without it, backups can't be
# read. To rotate: put the new key here and the old one in BACKUP_ENCRYPTION_OLD_KEYS.
BACKUP_ENCRYPTION_KEY = env_str("BACKUP_ENCRYPTION_KEY", "")
BACKUP_ENCRYPTION_OLD_KEYS = env_list("BACKUP_ENCRYPTION_OLD_KEYS")
# Where backups are built before upload (default: the system's temp folder).
BACKUP_WORK_DIR = env_str("BACKUP_WORK_DIR", "")
# ---------------------------------------------------------------------------
# Documents (M6): student and staff files and the school library, in a private bucket of
# their own (Cloudflare R2), separate from backups. Downloads are short-lived signed links.
# ---------------------------------------------------------------------------
# "" = off (uploads refused), "file" = a folder (local only), "s3".
DOCUMENTS_STORAGE = env_str("DOCUMENTS_STORAGE", "")
DOCUMENTS_DIR = env_str("DOCUMENTS_DIR", str(BASE_DIR / "media" / "documents"))
DOCUMENTS_S3_BUCKET = env_str("DOCUMENTS_S3_BUCKET", "")
DOCUMENTS_S3_ENDPOINT_URL = env_str(
    "DOCUMENTS_S3_ENDPOINT_URL", env_str("BACKUP_S3_ENDPOINT_URL", "")
)
DOCUMENTS_S3_REGION = env_str("DOCUMENTS_S3_REGION", env_str("BACKUP_S3_REGION", "auto"))
DOCUMENTS_S3_ACCESS_KEY_ID = env_str(
    "DOCUMENTS_S3_ACCESS_KEY_ID", env_str("BACKUP_S3_ACCESS_KEY_ID", "")
)
DOCUMENTS_S3_SECRET_ACCESS_KEY = env_str(
    "DOCUMENTS_S3_SECRET_ACCESS_KEY", env_str("BACKUP_S3_SECRET_ACCESS_KEY", "")
)
DOCUMENTS_MAX_MB = env_int("DOCUMENTS_MAX_MB", 10)
DOCUMENTS_LINK_SECONDS = env_int("DOCUMENTS_LINK_SECONDS", 300)  # signed download links

BACKUP_KEEP_DAILY = env_int("BACKUP_KEEP_DAILY", 14)
BACKUP_KEEP_WEEKLY = env_int("BACKUP_KEEP_WEEKLY", 8)
BACKUP_KEEP_MONTHLY = env_int("BACKUP_KEEP_MONTHLY", 12)
BACKUP_KEEP_OTHER_DAYS = env_int("BACKUP_KEEP_OTHER_DAYS", 30)  # manual, pre-restore
RESTORE_UNDO_DAYS = env_int("RESTORE_UNDO_DAYS", 7)  # the replaced database is kept this long
ARCHIVE_PURGE_AFTER_DAYS = env_int("ARCHIVE_PURGE_AFTER_DAYS", 90)
AUDIT_RETENTION_YEARS = env_int("AUDIT_RETENTION_YEARS", 7)

CELERY_BEAT_SCHEDULE = {
    "send-due-announcements": {
        "task": "apps.communication.tasks.send_due_announcements",
        "schedule": 60.0,  # seconds
    },
    "send-due-newsletters": {
        "task": "apps.newsletters.tasks.send_due_newsletters",
        "schedule": 60.0,
    },
    "end-support-sessions": {
        "task": "apps.support.tasks.tidy_support_sessions",
        "schedule": 300.0,  # lapsed requests, finished windows: the account is hidden again
    },
    "nightly-backups": {
        "task": "apps.backups.tasks.nightly",
        "schedule": crontab(hour=2, minute=0),
    },
    "backup-housekeeping": {  # retention, replaced databases after a restore
        "task": "apps.backups.tasks.housekeeping",
        "schedule": crontab(hour=5, minute=40),
    },
    "restore-drill": {  # restores one school's latest backup into a scratch database
        "task": "apps.backups.tasks.restore_drill",
        "schedule": crontab(hour=4, minute=10, day_of_week="sunday"),
    },
    "audit-retention": {
        "task": "apps.backups.tasks.audit_retention",
        "schedule": crontab(hour=3, minute=30, day_of_month="1"),
    },
    "chat-retention": {
        "task": "apps.communication.tasks.purge_old_messages",
        "schedule": crontab(hour=3, minute=10),  # C1: chat older than the school keeps it
    },
    "scheduled-reports": {
        "task": "apps.reports.tasks.send_scheduled_reports",
        "schedule": crontab(hour=6, minute=35),
    },
    "empty-recycle-bins": {  # Settings → Recycle bin keeps things 30 days
        "task": "apps.school.tasks.empty_recycle_bins",
        "schedule": crontab(hour=4, minute=50),
    },
    "check-online-fee-payments": {  # parents' Paystack payments nobody came back from
        "task": "apps.fees.tasks.check_online_payments",
        "schedule": crontab(minute=20),
    },
    "add-late-fees": {
        "task": "apps.fees.tasks.add_late_fees",
        "schedule": crontab(hour=6, minute=15),  # each morning (CELERY_TIMEZONE)
    },
    "hostel-late-exeats": {  # boarders not back from exeat on time
        "task": "apps.hostel.tasks.flag_late_exeats",
        "schedule": crontab(minute="*/15"),
    },
    "documents-expiring": {
        "task": "apps.documents.tasks.remind_expiring_documents",
        "schedule": crontab(hour=7, minute=35),
    },
    "library-overdue": {
        "task": "apps.library.tasks.remind_overdue_books",
        "schedule": crontab(hour=7, minute=10),
    },
    "invigilators-today": {
        "task": "apps.exams.tasks.remind_invigilators",
        "schedule": crontab(hour=6, minute=40),  # before the first paper
    },
    "lesson-notes-due": {
        "task": "apps.lesson_notes.tasks.remind_due_notes",
        "schedule": crontab(hour=7, minute=25),  # the morning of the due day
    },
    "platform-billing": {  # invoices, reminders, grace periods (apps.billing)
        "task": "apps.billing.tasks.run_billing",
        "schedule": crontab(hour=6, minute=5),
    },
    "paystack-reconcile": {  # checkouts nobody came back from
        "task": "apps.billing.tasks.reconcile_checkouts",
        "schedule": crontab(minute="*/15"),
    },
}

# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    # Closed by default: public endpoints opt out explicitly.
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_RATES": {
        "onboarding": env_str("THROTTLE_ONBOARDING", "5/hour"),
        "contact": env_str("THROTTLE_CONTACT", "10/hour"),
        "console_sign_in": env_str("THROTTLE_CONSOLE_SIGN_IN", "10/min"),
        "console_setup": env_str("THROTTLE_CONSOLE_SETUP", "20/hour"),
        "school_lookup": env_str("THROTTLE_SCHOOL_LOOKUP", "60/min"),
        # School sign-in (per IP; codes are also limited per phone number in apps.access)
        "school_sign_in": env_str("THROTTLE_SCHOOL_SIGN_IN", "20/min"),
        "school_code": env_str("THROTTLE_SCHOOL_CODE", "20/hour"),
        "school_links": env_str("THROTTLE_SCHOOL_LINKS", "60/hour"),
        "school_invitations": env_str("THROTTLE_SCHOOL_INVITATIONS", "300/hour"),
    },
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.PagePagination",
    "PAGE_SIZE": 25,
    # How many proxies sit in front of the app (Render: 1). Used to find the visitor's real
    # IP address for rate limits. Leave unset locally.
    "NUM_PROXIES": env_int("TRUSTED_PROXY_COUNT", 0) or None,
}

SPECTACULAR_SETTINGS = {
    "TITLE": f"{PRODUCT_NAME} API",
    "DESCRIPTION": "API for the school management platform: public website forms first.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
}
# The interactive docs at /api/docs/. On by default in development, off in production.
API_DOCS_ENABLED = env_bool("API_DOCS_ENABLED", False)

# Browsers on the marketing site (and, later, school addresses) call this API.
CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS", ["http://localhost:3000"])
# Optional regexes, e.g. for Vercel preview deployments: ^https://.*-yourteam\.vercel\.app$
CORS_ALLOWED_ORIGIN_REGEXES = env_list("CORS_ALLOWED_ORIGIN_REGEXES")
# Cross-origin callers are the public website's forms, which need no cookies. The console and
# the school app call /api on their own address (first-party), so CORS doesn't apply to them.
# Keeping credentials off means a script on an allowed origin can never ride a session.
CORS_ALLOW_CREDENTIALS = env_bool("CORS_ALLOW_CREDENTIALS", False)
CORS_URLS_REGEX = r"^/api/.*$"
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", CORS_ALLOWED_ORIGINS)
# The console sends its own Origin through its /api proxy, so it must be trusted too.
if CONSOLE_URL not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, CONSOLE_URL]
# The same for every school address (the school app forwards /api calls with its Origin).
_SCHOOL_ORIGIN = SCHOOL_URL_TEMPLATE.replace("{slug}", "*")
if _SCHOOL_ORIGIN not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, _SCHOOL_ORIGIN]

# ---------------------------------------------------------------------------
# Messaging: Arkesel for SMS (single and bulk), Resend for email (transactional and, from
# Phase 8's announcements, promotional and bulk).
# ---------------------------------------------------------------------------

SMS_BACKEND = env_str("SMS_BACKEND", "apps.messaging.sms.console.ConsoleSmsBackend")
ARKESEL_API_KEY = env_str("ARKESEL_API_KEY", "")
# Sender ID approved in your Arkesel account: up to 11 letters or digits.
ARKESEL_SENDER_ID = env_str("ARKESEL_SENDER_ID", "")
ARKESEL_SMS_URL = env_str("ARKESEL_SMS_URL", "https://sms.arkesel.com/api/v2/sms/send")
ARKESEL_TIMEOUT_SECONDS = env_int("ARKESEL_TIMEOUT_SECONDS", 15)

# Django 6.1's MAILERS replaces the old EMAIL_BACKEND setting. The environment variable is
# still called EMAIL_BACKEND: it picks the backend for the "default" mailer.
MAILERS = {
    "default": {
        # Locally: printed in the terminal, readable, with links on their own lines.
        "BACKEND": env_str("EMAIL_BACKEND", "apps.messaging.mail.console.EmailBackend"),
    },
}
ANYMAIL = {"RESEND_API_KEY": env_str("RESEND_API_KEY", "")}

# Paystack: schools pay KenteEdu online by Mobile Money or card (apps.billing, Phase 14).
# PAYMENTS_GATEWAY: "paystack" (needs PAYSTACK_SECRET_KEY), "fake" (nothing leaves the
# machine) or "" (online payment off: schools pay by bank transfer, staff record it).
# Webhook URL for the Paystack dashboard: <API_PUBLIC_URL>/api/v1/billing/paystack/webhook/
PAYSTACK_SECRET_KEY = env_str("PAYSTACK_SECRET_KEY", "")
PAYSTACK_PUBLIC_KEY = env_str("PAYSTACK_PUBLIC_KEY", "")
PAYSTACK_API_URL = env_str("PAYSTACK_API_URL", "https://api.paystack.co")
PAYSTACK_TIMEOUT_SECONDS = env_int("PAYSTACK_TIMEOUT_SECONDS", 20)
PAYMENTS_GATEWAY = env_str("PAYMENTS_GATEWAY", "paystack" if PAYSTACK_SECRET_KEY else "")
PAYMENTS_FAKE_AUTOPAY = env_bool("PAYMENTS_FAKE_AUTOPAY", False)
# Parents' fee payments (apps.fees.services.online) settle to each school's own Paystack
# subaccount. KenteEdu's share of each payment, in whole percent (0: none), and who pays
# Paystack's fee: "subaccount" (the school) or "account" (KenteEdu).
FEE_PAYMENTS_PLATFORM_PERCENT = env_int("FEE_PAYMENTS_PLATFORM_PERCENT", 0)
FEE_PAYMENTS_BEARER = env_str("FEE_PAYMENTS_BEARER", "subaccount")
DEFAULT_FROM_EMAIL = env_str("DEFAULT_FROM_EMAIL", f"{PRODUCT_NAME} <onboarding@localhost>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# Newsletters (G2b, apps.newsletters): promotional mail from its own sending subdomain in
# Resend (e.g. news@news.yourdomain.com), so it never affects the delivery of password
# resets and invitations. Empty: newsletters can be written but not sent. The name shown is
# the school's (or the product's); only the address is taken from here.
NEWSLETTER_FROM_EMAIL = env_str("NEWSLETTER_FROM_EMAIL", "")
RESEND_API_URL = env_str("RESEND_API_URL", "https://api.resend.com")
# Resend → Webhooks → the endpoint's signing secret (whsec_…), for opens, clicks, bounces.
# Endpoint: <API_PUBLIC_URL>/api/v1/newsletters/resend/webhook/. Empty: no stats.
RESEND_WEBHOOK_SECRET = env_str("RESEND_WEBHOOK_SECRET", "")
# Resend allows a few requests a second: a short pause between chunks of 100.
NEWSLETTER_BATCH_PAUSE_MS = env_int("NEWSLETTER_BATCH_PAUSE_MS", 600)
NEWSLETTER_TIMEOUT_SECONDS = env_int("NEWSLETTER_TIMEOUT_SECONDS", 30)

# Who hears about new join requests and contact messages.
ONBOARDING_ALERT_EMAILS = env_list("ONBOARDING_ALERT_EMAILS")
CONTACT_ALERT_EMAILS = env_list("CONTACT_ALERT_EMAILS", ONBOARDING_ALERT_EMAILS)

# ---------------------------------------------------------------------------
# Security (production tightens these further)
# ---------------------------------------------------------------------------

X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# JSON (not an HTML page) when a CSRF check fails on an API call.
CSRF_FAILURE_VIEW = "apps.core.views.csrf_failure"
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True

# ---------------------------------------------------------------------------
# Logging: everything to the console, which Render collects.
# ---------------------------------------------------------------------------

LOG_LEVEL = env_str("LOG_LEVEL", "INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django.db.backends": {"level": "WARNING"},
        "celery": {"level": LOG_LEVEL},
    },
}


# ---------------------------------------------------------------------------
# Live updates (G2): new chat messages and notifications pushed over a WebSocket. The school
# app's /api forwarding can't carry WebSockets, so the browser connects to the API's own
# address with a one-minute ticket (apps/live). Polling stays as the fallback.
# ---------------------------------------------------------------------------
ASGI_APPLICATION = "config.asgi.application"
LIVE_ENABLED = env_bool("LIVE_ENABLED", True)
# wss://api.<domain>/ws/live/ by default, from API_PUBLIC_URL.
LIVE_URL = env_str("LIVE_URL", API_PUBLIC_URL.replace("http", "ws", 1) + "/ws/live/")
# Browsers allowed to open it: the schools' addresses.
LIVE_ALLOWED_ORIGINS = env_list("LIVE_ALLOWED_ORIGINS") or [
    TENANT_ROOT_DOMAIN,
    f".{TENANT_ROOT_DOMAIN}",
]
# Each live connection waits on Redis for up to 5 seconds at a time (channels_redis's
# BZPOPMIN). redis-py 8 gives every connection a 5-second read timeout by default, so the
# read gave up at the same moment Redis answered: "Timeout reading from …", the WebSocket
# dropped and reconnected every few seconds. The read timeout must be longer than the wait.
LIVE_REDIS_SOCKET_TIMEOUT = env_int("LIVE_REDIS_SOCKET_TIMEOUT", 30)
if REDIS_URL:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [
                    {
                        "address": REDIS_URL,
                        "socket_timeout": LIVE_REDIS_SOCKET_TIMEOUT,
                        "socket_connect_timeout": 5,
                        "health_check_interval": 25,
                    }
                ],
                "prefix": "kenteedu-live",
            },
        }
    }
else:  # one process (runserver): no Redis needed
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# ---------------------------------------------------------------------------
# Phone notifications (Web Push, P1): the installed school app on Android, iPhone (added to the
# Home Screen) and desktop browsers. Off until WEB_PUSH_PRIVATE_KEY is set; make one with
# `python manage.py generate_push_keys`. The public key is worked out from it. Never change
# the key once people have turned push on: every phone would have to turn it on again.
# ---------------------------------------------------------------------------
WEB_PUSH_PRIVATE_KEY = env_str("WEB_PUSH_PRIVATE_KEY", "")
# Push services contact this address about problems (a mailto: or https: address).
WEB_PUSH_CONTACT = env_str("WEB_PUSH_CONTACT", "") or (
    f"mailto:{SUPPORT_EMAIL}" if SUPPORT_EMAIL else ""
)
WEB_PUSH_TIMEOUT_SECONDS = env_int("WEB_PUSH_TIMEOUT_SECONDS", 10)
WEB_PUSH_TTL_SECONDS = env_int("WEB_PUSH_TTL_SECONDS", 12 * 60 * 60)  # kept while a phone is off

# ---------------------------------------------------------------------------
# Error monitoring (Sentry): off until SENTRY_DSN is set. config/monitoring.py keeps personal
# data out (no cookies, bodies, IPs or users; tokens cut out of addresses).
# ---------------------------------------------------------------------------
SENTRY_DSN = env_str("SENTRY_DSN", "")
SENTRY_ENVIRONMENT = env_str(
    "SENTRY_ENVIRONMENT", "production" if env_str("RENDER", "") else "development"
)
SENTRY_SERVICE = env_str("SENTRY_SERVICE", "web")  # "worker" on the Celery service
SENTRY_TRACES_SAMPLE_RATE = float(env_str("SENTRY_TRACES_SAMPLE_RATE", "0") or 0)

from config.monitoring import init as _init_monitoring

SENTRY_ON = _init_monitoring(
    dsn=SENTRY_DSN,
    environment=SENTRY_ENVIRONMENT,
    release=APP_RELEASE,
    traces=SENTRY_TRACES_SAMPLE_RATE,
    service=SENTRY_SERVICE,
)
