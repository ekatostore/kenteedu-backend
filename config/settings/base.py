from pathlib import Path

import dj_database_url
from celery.schedules import crontab
from dotenv import load_dotenv

from config.env import env_bool, env_int, env_list, env_str

BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_dotenv(BASE_DIR / ".env")

SECRET_KEY = env_str("SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS: list[str] = env_list("ALLOWED_HOSTS")


PRODUCT_NAME = env_str("PRODUCT_NAME", "KenteEdu")
SITE_URL = env_str("SITE_URL", "http://localhost:3000").rstrip("/")
API_PUBLIC_URL = env_str("API_PUBLIC_URL", "http://localhost:8000").rstrip("/")
TENANT_ROOT_DOMAIN = env_str("TENANT_ROOT_DOMAIN", "localhost").lower()
APP_RELEASE = env_str("APP_RELEASE", "") or env_str("RENDER_GIT_COMMIT", "dev")[:12]
DEFAULT_DATABASE_REGION = env_str("DEFAULT_DATABASE_REGION", "Frankfurt")
TENANT_DB_CONN_MAX_AGE = env_int("TENANT_DB_CONN_MAX_AGE", 0)
SCHOOL_LOOKUP_CACHE_SECONDS = env_int("SCHOOL_LOOKUP_CACHE_SECONDS", 60)
SCHOOL_URL_TEMPLATE = env_str("SCHOOL_URL_TEMPLATE", "https://{slug}." + TENANT_ROOT_DOMAIN)

SUPPORT_PHONE = env_str("SUPPORT_PHONE", "")
SUPPORT_EMAIL = env_str("SUPPORT_EMAIL", "")
ADMIN_URL = env_str("ADMIN_URL", "admin/")
DJANGO_ADMIN_ENABLED = env_bool("DJANGO_ADMIN_ENABLED", False)
CONSOLE_URL = env_str("CONSOLE_URL", "http://localhost:3001").rstrip("/")
CONSOLE_SESSION_HOURS = env_int("CONSOLE_SESSION_HOURS", 8)

FIELD_ENCRYPTION_KEY = env_str("FIELD_ENCRYPTION_KEY", "")
FIELD_ENCRYPTION_OLD_KEYS = env_list("FIELD_ENCRYPTION_OLD_KEYS")


DJANGO_APPS = [
    "daphne",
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
    "newsletters",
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
    "apps.core.middleware.ApiHeadersMiddleware",
    "corsheaders.middleware.CorsMiddleware",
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


LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Accra"
USE_I18N = True
USE_TZ = True


STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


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
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ALWAYS_EAGER = env_bool("CELERY_TASK_ALWAYS_EAGER", False)
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SOFT_TIME_LIMIT = 100
CELERY_TASK_TIME_LIMIT = 120
CELERY_TIMEZONE = TIME_ZONE

BACKUP_STORAGE = env_str("BACKUP_STORAGE", "")
BACKUP_DIR = env_str("BACKUP_DIR", str(BASE_DIR / "backups"))
BACKUP_S3_BUCKET = env_str("BACKUP_S3_BUCKET", "")
BACKUP_S3_ENDPOINT_URL = env_str("BACKUP_S3_ENDPOINT_URL", "")
BACKUP_S3_REGION = env_str("BACKUP_S3_REGION", "auto")
BACKUP_S3_ACCESS_KEY_ID = env_str("BACKUP_S3_ACCESS_KEY_ID", "")
BACKUP_S3_SECRET_ACCESS_KEY = env_str("BACKUP_S3_SECRET_ACCESS_KEY", "")
BACKUP_ENCRYPTION_KEY = env_str("BACKUP_ENCRYPTION_KEY", "")
BACKUP_ENCRYPTION_OLD_KEYS = env_list("BACKUP_ENCRYPTION_OLD_KEYS")
BACKUP_WORK_DIR = env_str("BACKUP_WORK_DIR", "")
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
DOCUMENTS_LINK_SECONDS = env_int("DOCUMENTS_LINK_SECONDS", 300)

BACKUP_KEEP_DAILY = env_int("BACKUP_KEEP_DAILY", 14)
BACKUP_KEEP_WEEKLY = env_int("BACKUP_KEEP_WEEKLY", 8)
BACKUP_KEEP_MONTHLY = env_int("BACKUP_KEEP_MONTHLY", 12)
BACKUP_KEEP_OTHER_DAYS = env_int("BACKUP_KEEP_OTHER_DAYS", 30)
RESTORE_UNDO_DAYS = env_int("RESTORE_UNDO_DAYS", 7)
ARCHIVE_PURGE_AFTER_DAYS = env_int("ARCHIVE_PURGE_AFTER_DAYS", 90)
AUDIT_RETENTION_YEARS = env_int("AUDIT_RETENTION_YEARS", 7)

CELERY_BEAT_SCHEDULE = {
    "send-due-announcements": {
        "task": "apps.communication.tasks.send_due_announcements",
        "schedule": 60.0,
    },
    "send-due-newsletters": {
        "task": "apps.newsletters.tasks.send_due_newsletters",
        "schedule": 60.0,
    },
    "end-support-sessions": {
        "task": "apps.support.tasks.tidy_support_sessions",
        "schedule": 300.0,
    },
    "nightly-backups": {
        "task": "apps.backups.tasks.nightly",
        "schedule": crontab(hour=2, minute=0),
    },
    "backup-housekeeping": {
        "task": "apps.backups.tasks.housekeeping",
        "schedule": crontab(hour=5, minute=40),
    },
    "restore-drill": {
        "task": "apps.backups.tasks.restore_drill",
        "schedule": crontab(hour=4, minute=10, day_of_week="sunday"),
    },
    "audit-retention": {
        "task": "apps.backups.tasks.audit_retention",
        "schedule": crontab(hour=3, minute=30, day_of_month="1"),
    },
    "chat-retention": {
        "task": "apps.communication.tasks.purge_old_messages",
        "schedule": crontab(hour=3, minute=10),
    },
    "scheduled-reports": {
        "task": "apps.reports.tasks.send_scheduled_reports",
        "schedule": crontab(hour=6, minute=35),
    },
    "empty-recycle-bins": {
        "task": "apps.school.tasks.empty_recycle_bins",
        "schedule": crontab(hour=4, minute=50),
    },
    "check-online-fee-payments": {
        "task": "apps.fees.tasks.check_online_payments",
        "schedule": crontab(minute=20),
    },
    "add-late-fees": {
        "task": "apps.fees.tasks.add_late_fees",
        "schedule": crontab(hour=6, minute=15),
    },
    "hostel-late-exeats": {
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
        "schedule": crontab(hour=6, minute=40),
    },
    "lesson-notes-due": {
        "task": "apps.lesson_notes.tasks.remind_due_notes",
        "schedule": crontab(hour=7, minute=25),
    },
    "platform-billing": {
        "task": "apps.billing.tasks.run_billing",
        "schedule": crontab(hour=6, minute=5),
    },
    "paystack-reconcile": {
        "task": "apps.billing.tasks.reconcile_checkouts",
        "schedule": crontab(minute="*/15"),
    },
}


REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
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
        "school_sign_in": env_str("THROTTLE_SCHOOL_SIGN_IN", "20/min"),
        "school_code": env_str("THROTTLE_SCHOOL_CODE", "20/hour"),
        "school_links": env_str("THROTTLE_SCHOOL_LINKS", "60/hour"),
        "school_invitations": env_str("THROTTLE_SCHOOL_INVITATIONS", "300/hour"),
    },
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.PagePagination",
    "PAGE_SIZE": 25,
    "NUM_PROXIES": env_int("TRUSTED_PROXY_COUNT", 0) or None,
}

SPECTACULAR_SETTINGS = {
    "TITLE": f"{PRODUCT_NAME} API",
    "DESCRIPTION": "API for the school management platform: public website forms first.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
}
API_DOCS_ENABLED = env_bool("API_DOCS_ENABLED", False)

CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS", ["http://localhost:3000"])
CORS_ALLOWED_ORIGIN_REGEXES = env_list("CORS_ALLOWED_ORIGIN_REGEXES")
CORS_ALLOW_CREDENTIALS = env_bool("CORS_ALLOW_CREDENTIALS", False)
CORS_URLS_REGEX = r"^/api/.*$"
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", CORS_ALLOWED_ORIGINS)
if CONSOLE_URL not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, CONSOLE_URL]
_SCHOOL_ORIGIN = SCHOOL_URL_TEMPLATE.replace("{slug}", "*")
if _SCHOOL_ORIGIN not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, _SCHOOL_ORIGIN]


SMS_BACKEND = env_str("SMS_BACKEND", "apps.messaging.sms.console.ConsoleSmsBackend")
ARKESEL_API_KEY = env_str("ARKESEL_API_KEY", "")
ARKESEL_SENDER_ID = env_str("ARKESEL_SENDER_ID", "")
ARKESEL_SMS_URL = env_str("ARKESEL_SMS_URL", "https://sms.arkesel.com/api/v2/sms/send")
ARKESEL_TIMEOUT_SECONDS = env_int("ARKESEL_TIMEOUT_SECONDS", 15)

MAILERS = {
    "default": {
        "BACKEND": env_str("EMAIL_BACKEND", "apps.messaging.mail.console.EmailBackend"),
    },
}
ANYMAIL = {"RESEND_API_KEY": env_str("RESEND_API_KEY", "")}

PAYSTACK_SECRET_KEY = env_str("PAYSTACK_SECRET_KEY", "")
PAYSTACK_PUBLIC_KEY = env_str("PAYSTACK_PUBLIC_KEY", "")
PAYSTACK_API_URL = env_str("PAYSTACK_API_URL", "https://api.paystack.co")
PAYSTACK_TIMEOUT_SECONDS = env_int("PAYSTACK_TIMEOUT_SECONDS", 20)
PAYMENTS_GATEWAY = env_str("PAYMENTS_GATEWAY", "paystack" if PAYSTACK_SECRET_KEY else "")
PAYMENTS_FAKE_AUTOPAY = env_bool("PAYMENTS_FAKE_AUTOPAY", False)
FEE_PAYMENTS_PLATFORM_PERCENT = env_int("FEE_PAYMENTS_PLATFORM_PERCENT", 0)
FEE_PAYMENTS_BEARER = env_str("FEE_PAYMENTS_BEARER", "subaccount")
DEFAULT_FROM_EMAIL = env_str("DEFAULT_FROM_EMAIL", f"{PRODUCT_NAME} <onboarding@localhost>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

NEWSLETTER_FROM_EMAIL = env_str("NEWSLETTER_FROM_EMAIL", "")
RESEND_API_URL = env_str("RESEND_API_URL", "https://api.resend.com")
RESEND_WEBHOOK_SECRET = env_str("RESEND_WEBHOOK_SECRET", "")
NEWSLETTER_BATCH_PAUSE_MS = env_int("NEWSLETTER_BATCH_PAUSE_MS", 600)
NEWSLETTER_TIMEOUT_SECONDS = env_int("NEWSLETTER_TIMEOUT_SECONDS", 30)

ONBOARDING_ALERT_EMAILS = env_list("ONBOARDING_ALERT_EMAILS")
CONTACT_ALERT_EMAILS = env_list("CONTACT_ALERT_EMAILS", ONBOARDING_ALERT_EMAILS)


X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "apps.core.views.csrf_failure"
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True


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


ASGI_APPLICATION = "config.asgi.application"
LIVE_ENABLED = env_bool("LIVE_ENABLED", True)
LIVE_URL = env_str("LIVE_URL", API_PUBLIC_URL.replace("http", "ws", 1) + "/ws/live/")
LIVE_ALLOWED_ORIGINS = env_list("LIVE_ALLOWED_ORIGINS") or [
    TENANT_ROOT_DOMAIN,
    f".{TENANT_ROOT_DOMAIN}",
]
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
else:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

WEB_PUSH_PRIVATE_KEY = env_str("WEB_PUSH_PRIVATE_KEY", "")
WEB_PUSH_CONTACT = env_str("WEB_PUSH_CONTACT", "") or (
    f"mailto:{SUPPORT_EMAIL}" if SUPPORT_EMAIL else ""
)
WEB_PUSH_TIMEOUT_SECONDS = env_int("WEB_PUSH_TIMEOUT_SECONDS", 10)
WEB_PUSH_TTL_SECONDS = env_int("WEB_PUSH_TTL_SECONDS", 12 * 60 * 60)

SENTRY_DSN = env_str("SENTRY_DSN", "")
SENTRY_ENVIRONMENT = env_str(
    "SENTRY_ENVIRONMENT", "production" if env_str("RENDER", "") else "development"
)
SENTRY_SERVICE = env_str("SENTRY_SERVICE", "web")
SENTRY_TRACES_SAMPLE_RATE = float(env_str("SENTRY_TRACES_SAMPLE_RATE", "0") or 0)

from config.monitoring import init as _init_monitoring

SENTRY_ON = _init_monitoring(
    dsn=SENTRY_DSN,
    environment=SENTRY_ENVIRONMENT,
    release=APP_RELEASE,
    traces=SENTRY_TRACES_SAMPLE_RATE,
    service=SENTRY_SERVICE,
)
