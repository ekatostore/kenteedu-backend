"""Is this deployment ready for schools? The checks behind `python manage.py check_deploy`
and the console's System health page.

Each check says ok, warn (works, but something is off or missing) or fail (fix before going
live), with what to do about it. The quick checks read settings and the database; with
probe=True they also ask Resend, Arkesel, Paystack and the storage buckets whether the keys
work (a few seconds, so the console caches the answer).
"""

import time
from dataclasses import asdict, dataclass
from email.utils import parseaddr

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

OK, WARN, FAIL = "ok", "warn", "fail"
AREAS = {
    "core": "Security and addresses",
    "database": "Database and schools",
    "jobs": "Background jobs",
    "messages": "Email and SMS",
    "payments": "Payments",
    "storage": "Backups and files",
    "monitoring": "Monitoring",
    "platform": "Platform",
}
BEAT_KEY = "health:beat"  # set every minute by the beat (apps.newsletters.tasks)
PROBE_SECONDS = 300


@dataclass
class Check:
    key: str
    area: str
    label: str
    status: str
    detail: str = ""
    fix: str = ""


def _domain(address: str) -> str:
    return parseaddr(address or "")[1].rpartition("@")[2].lower()


def _https(name: str, value: str) -> Check:
    good = (value or "").startswith("https://")
    return Check(
        f"https_{name.lower()}",
        "core",
        f"{name} uses https",
        OK if good else FAIL,
        value or "not set",
        "" if good else f"Set {name} to the https:// address.",
    )


# --- the quick checks ---------------------------------------------------------------------------


def _core() -> list[Check]:
    found = []
    weak = (
        len(settings.SECRET_KEY) < 50
        or "insecure" in settings.SECRET_KEY
        or "dev-only" in settings.SECRET_KEY
    )
    found.append(
        Check(
            "secret_key",
            "core",
            "SECRET_KEY is long and random",
            FAIL if weak else OK,
            "" if not weak else "Too short, or a development value.",
            'Generate one: python -c "import secrets; print(secrets.token_urlsafe(64))"',
        )
    )
    key = settings.FIELD_ENCRYPTION_KEY
    bad = len(key) < 32 or "dev-only" in key or "test-only" in key
    found.append(
        Check(
            "field_key",
            "core",
            "FIELD_ENCRYPTION_KEY is set",
            FAIL if bad else OK,
            "Encrypts authenticator secrets, health notes and ID numbers.",
            "Set a long random value, and keep a copy in the password manager." if bad else "",
        )
    )
    found.append(
        Check(
            "debug",
            "core",
            "DEBUG is off",
            FAIL if settings.DEBUG else OK,
            "",
            "Use config.settings.production on Render." if settings.DEBUG else "",
        )
    )
    hosts = settings.ALLOWED_HOSTS
    found.append(
        Check(
            "hosts",
            "core",
            "ALLOWED_HOSTS names the API",
            FAIL if (not hosts or "*" in hosts) else OK,
            ", ".join(hosts[:4]) or "empty",
            "Set ALLOWED_HOSTS=api.yourdomain.com" if not hosts else "",
        )
    )
    root = settings.TENANT_ROOT_DOMAIN
    found.append(
        Check(
            "root_domain",
            "core",
            "TENANT_ROOT_DOMAIN is the real domain",
            FAIL if root in ("", "localhost") else OK,
            root or "not set",
            "Set TENANT_ROOT_DOMAIN=yourdomain.com" if root in ("", "localhost") else "",
        )
    )
    for name in ("API_PUBLIC_URL", "SITE_URL", "CONSOLE_URL", "SCHOOL_URL_TEMPLATE"):
        found.append(_https(name, getattr(settings, name, "")))
    proxies = settings.REST_FRAMEWORK.get("NUM_PROXIES")
    found.append(
        Check(
            "proxies",
            "core",
            "TRUSTED_PROXY_COUNT is 2 (Vercel → Render)",
            OK if proxies == 2 else WARN,
            f"now {proxies or 0}",
            ""
            if proxies == 2
            else "Set TRUSTED_PROXY_COUNT=2 so sign-in limits see the real address.",
        )
    )
    return found


def _database() -> list[Check]:
    from django.db import DEFAULT_DB_ALIAS, connections
    from django.db.migrations.executor import MigrationExecutor

    from apps.tenancy import statuses
    from apps.tenancy.models import School

    try:
        connection = connections[DEFAULT_DB_ALIAS]
        connection.ensure_connection()
        plan = MigrationExecutor(connection).migration_plan(
            MigrationExecutor(connection).loader.graph.leaf_nodes()
        )
    except Exception as error:
        return [
            Check(
                "database",
                "database",
                "The platform database answers",
                FAIL,
                str(error)[:200],
                "Check DATABASE_URL.",
            )
        ]
    found = [
        Check("database", "database", "The platform database answers", OK, connection.vendor),
        Check(
            "migrations",
            "database",
            "Platform migrations are applied",
            FAIL if plan else OK,
            f"{len(plan)} waiting" if plan else "",
            "Run python manage.py migrate (Render runs it on each deploy)." if plan else "",
        ),
    ]
    live = School.objects.filter(status__in=statuses.SERVABLE | {statuses.SUSPENDED})
    unhealthy = live.exclude(database_status=statuses.DB_HEALTHY).count()
    found.append(
        Check(
            "schools",
            "database",
            "Every school's database is healthy",
            WARN if unhealthy else OK,
            f"{live.count()} schools · {unhealthy} need attention",
            "Open Databases in the console and run the migration again." if unhealthy else "",
        )
    )
    return found


def _jobs() -> list[Check]:
    found = []
    eager = settings.CELERY_TASK_ALWAYS_EAGER
    found.append(
        Check(
            "eager",
            "jobs",
            "Jobs run on the worker",
            FAIL if eager and not settings.DEBUG else OK,
            "in the request (development)" if eager else "",
            "Set CELERY_TASK_ALWAYS_EAGER=false." if eager and not settings.DEBUG else "",
        )
    )
    if not settings.REDIS_URL:
        found.append(
            Check(
                "redis",
                "jobs",
                "Redis is reachable",
                FAIL if not settings.DEBUG else WARN,
                "REDIS_URL isn't set",
                "Set REDIS_URL to the Render Key Value internal URL.",
            )
        )
    else:
        try:
            import redis

            redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3).ping()
            found.append(Check("redis", "jobs", "Redis is reachable", OK))
        except Exception as error:
            found.append(
                Check(
                    "redis",
                    "jobs",
                    "Redis is reachable",
                    FAIL,
                    str(error)[:200],
                    "Check REDIS_URL.",
                )
            )
    beat = cache.get(BEAT_KEY)
    if beat is None:
        found.append(
            Check(
                "beat",
                "jobs",
                "The worker's beat is running",
                WARN,
                "No beat seen yet",
                "Start the worker with --beat (render.yaml does).",
            )
        )
    else:
        age = time.time() - beat
        found.append(
            Check(
                "beat",
                "jobs",
                "The worker's beat is running",
                OK if age < 300 else FAIL,
                f"last tick {int(age // 60)} min ago",
                "" if age < 300 else "Restart the worker.",
            )
        )
    layer = settings.CHANNEL_LAYERS["default"]["BACKEND"]
    shared = "redis" in layer.lower()
    found.append(
        Check(
            "live",
            "jobs",
            "Live updates are shared through Redis",
            OK if shared else WARN,
            "" if shared else "In-memory: only within one process",
            "" if shared else "Set REDIS_URL on the web service and the worker.",
        )
    )
    return found


def _messages() -> list[Check]:
    from apps.messaging.services import email_backend_name

    found = []
    resend = email_backend_name() == "resend" and bool(settings.ANYMAIL.get("RESEND_API_KEY"))
    found.append(
        Check(
            "email",
            "messages",
            "Email goes through Resend",
            OK if resend else FAIL,
            email_backend_name(),
            ""
            if resend
            else "Set EMAIL_BACKEND=anymail.backends.resend.EmailBackend and RESEND_API_KEY.",
        )
    )
    sender = _domain(settings.DEFAULT_FROM_EMAIL)
    found.append(
        Check(
            "from_email",
            "messages",
            "DEFAULT_FROM_EMAIL is on your domain",
            FAIL if sender in ("", "localhost") else OK,
            settings.DEFAULT_FROM_EMAIL,
            "Set DEFAULT_FROM_EMAIL=KenteEdu <onboarding@yourdomain.com> (verified in Resend).",
        )
    )
    news = _domain(settings.NEWSLETTER_FROM_EMAIL)
    if not news:
        found.append(
            Check(
                "newsletters",
                "messages",
                "Newsletters have their own sending address",
                WARN,
                "Off: newsletters can be written, not sent",
                "Set NEWSLETTER_FROM_EMAIL=news@news.yourdomain.com (its own Resend subdomain).",
            )
        )
    else:
        found.append(
            Check(
                "newsletters",
                "messages",
                "Newsletters have their own sending address",
                FAIL if news == sender else OK,
                settings.NEWSLETTER_FROM_EMAIL,
                "Use a separate subdomain from DEFAULT_FROM_EMAIL." if news == sender else "",
            )
        )
    found.append(
        Check(
            "newsletter_stats",
            "messages",
            "Newsletter stats come back from Resend",
            OK if settings.RESEND_WEBHOOK_SECRET else WARN,
            "",
            ""
            if settings.RESEND_WEBHOOK_SECRET
            else "Add the webhook in Resend and set RESEND_WEBHOOK_SECRET.",
        )
    )
    arkesel = settings.SMS_BACKEND.endswith("ArkeselSmsBackend") and bool(settings.ARKESEL_API_KEY)
    found.append(
        Check(
            "sms",
            "messages",
            "SMS goes through Arkesel",
            OK if arkesel else FAIL,
            settings.SMS_BACKEND.rsplit(".", 1)[-1],
            ""
            if arkesel
            else "Set SMS_BACKEND to the Arkesel backend (README §7) and ARKESEL_API_KEY.",
        )
    )
    sender_id = settings.ARKESEL_SENDER_ID
    good_id = 0 < len(sender_id) <= 11
    found.append(
        Check(
            "sender_id",
            "messages",
            "The SMS sender ID is approved and short",
            OK if good_id else FAIL,
            sender_id or "not set",
            "" if good_id else "Set ARKESEL_SENDER_ID (up to 11 characters, approved by Arkesel).",
        )
    )
    from apps.communication.services import push

    push_on = push.available()
    found.append(
        Check(
            "push",
            "messages",
            "Phone notifications (Web Push) can be sent",
            OK if push_on else WARN,
            settings.WEB_PUSH_CONTACT if push_on else "off",
            ""
            if push_on
            else (
                "Run python manage.py generate_push_keys and set WEB_PUSH_PRIVATE_KEY on the web"
                " service and worker (and WEB_PUSH_CONTACT or SUPPORT_EMAIL)."
            ),
        )
    )
    return found


def _payments() -> list[Check]:
    gateway = settings.PAYMENTS_GATEWAY
    key = settings.PAYSTACK_SECRET_KEY
    if gateway == "fake":
        return [
            Check(
                "paystack",
                "payments",
                "Online payments are real",
                FAIL if not settings.DEBUG else WARN,
                "Pretend payments (fake)",
                "Set PAYSTACK_SECRET_KEY and PAYMENTS_GATEWAY=paystack.",
            )
        ]
    if not gateway:
        return [
            Check(
                "paystack",
                "payments",
                "Online payments are on",
                WARN,
                "Off: bank transfer only",
                "Set PAYSTACK_SECRET_KEY to take Mobile Money and card payments.",
            )
        ]
    live = key.startswith("sk_live_")
    return [
        Check(
            "paystack",
            "payments",
            "Paystack uses the live key",
            OK if live else WARN,
            "live" if live else "test key",
            "" if live else "Use the sk_live_ key in production.",
        ),
        Check(
            "paystack_webhook",
            "payments",
            "Paystack's webhook points here",
            OK,
            f"{settings.API_PUBLIC_URL}/api/v1/billing/paystack/webhook/",
            "Paste this address in Paystack → Settings → API keys & webhooks.",
        ),
    ]


def _storage() -> list[Check]:
    found = []
    if settings.BACKUP_STORAGE != "s3":
        found.append(
            Check(
                "backups",
                "storage",
                "Backups go to a bucket",
                FAIL if not settings.DEBUG else WARN,
                settings.BACKUP_STORAGE or "off",
                "Set BACKUP_STORAGE=s3 with the R2 bucket and keys.",
            )
        )
    else:
        key = settings.BACKUP_ENCRYPTION_KEY
        found.append(
            Check("backups", "storage", "Backups go to a bucket", OK, settings.BACKUP_S3_BUCKET)
        )
        found.append(
            Check(
                "backup_key",
                "storage",
                "Backups are encrypted with your own key",
                OK if len(key) >= 32 and "dev-only" not in key else FAIL,
                "",
                "Set BACKUP_ENCRYPTION_KEY, and keep a copy in the password manager.",
            )
        )
    if settings.DOCUMENTS_STORAGE != "s3":
        found.append(
            Check(
                "documents",
                "storage",
                "Uploads (documents, photos, pictures) go to a bucket",
                WARN,
                settings.DOCUMENTS_STORAGE or "off",
                "Set DOCUMENTS_STORAGE=s3 and DOCUMENTS_S3_BUCKET (not the backups bucket).",
            )
        )
    else:
        found.append(
            Check(
                "documents",
                "storage",
                "Uploads (documents, photos, pictures) go to a bucket",
                OK,
                settings.DOCUMENTS_S3_BUCKET,
            )
        )
    return found


def _monitoring() -> list[Check]:
    on = getattr(settings, "SENTRY_ON", False)
    return [
        Check(
            "sentry",
            "monitoring",
            "Errors are reported to Sentry",
            OK if on else WARN,
            settings.SENTRY_ENVIRONMENT if on else "off",
            "" if on else "Set SENTRY_DSN on the web service and the worker.",
        ),
    ]


def _platform() -> list[Check]:
    from apps.console import roles
    from apps.console.models import PlatformSettings, StaffAccount
    from apps.tenancy.models import Plan

    found = []
    admins = StaffAccount.objects.filter(role=roles.SUPER_ADMIN, is_active=True)
    with_two_step = sum(1 for a in admins if a.two_step_enabled)
    found.append(
        Check(
            "super_admin",
            "platform",
            "A Platform Super Admin can sign in",
            OK if with_two_step else FAIL,
            f"{admins.count()} Super Admin(s)",
            "" if with_two_step else "Run python manage.py create_platform_admin.",
        )
    )
    found.append(
        Check(
            "plans",
            "platform",
            "Plans and prices are set",
            OK if Plan.objects.exists() else FAIL,
            "",
            "" if Plan.objects.exists() else "Open Billing → Plans & pricing.",
        )
    )
    platform = PlatformSettings.load()
    contact = platform.support_phone or platform.support_email
    found.append(
        Check(
            "support_contact",
            "platform",
            "Schools can reach support",
            OK if contact else WARN,
            " · ".join(p for p in (platform.support_phone, platform.support_email) if p),
            "" if contact else "Add the support phone and email in Settings.",
        )
    )
    alerts = platform.onboarding_alert_emails or settings.ONBOARDING_ALERT_EMAILS
    found.append(
        Check(
            "alerts",
            "platform",
            "Someone hears about new join requests",
            OK if alerts else WARN,
            ", ".join(alerts[:3]),
            "" if alerts else "Set ONBOARDING_ALERT_EMAILS or add them in Settings.",
        )
    )
    return found


# --- probes (they call the providers) --------------------------------------------------------


def _probe_resend() -> Check:
    import requests

    key = settings.ANYMAIL.get("RESEND_API_KEY", "")
    if not key:
        return Check("resend_key", "messages", "Resend accepts the API key", WARN, "no key")
    try:
        answer = requests.get(
            f"{settings.RESEND_API_URL.rstrip('/')}/domains",
            headers={"Authorization": f"Bearer {key}"},
            timeout=8,
        )
    except requests.RequestException as error:
        return Check("resend_key", "messages", "Resend accepts the API key", FAIL, str(error)[:200])
    if answer.status_code >= 400:
        return Check(
            "resend_key",
            "messages",
            "Resend accepts the API key",
            FAIL,
            f"Resend answered {answer.status_code}",
            "Check RESEND_API_KEY.",
        )
    domains = {d.get("name"): d.get("status") for d in (answer.json().get("data") or [])}
    wanted = {
        d
        for d in (_domain(settings.DEFAULT_FROM_EMAIL), _domain(settings.NEWSLETTER_FROM_EMAIL))
        if d
    }
    missing = [d for d in wanted if domains.get(d) != "verified"]
    return Check(
        "resend_key",
        "messages",
        "Resend accepts the key and the domains are verified",
        FAIL if missing else OK,
        ", ".join(f"{d}: {domains.get(d, 'not added')}" for d in sorted(wanted)),
        f"Verify {', '.join(missing)} in Resend → Domains." if missing else "",
    )


def _probe_arkesel() -> Check:
    from apps.messaging.services import get_sms_backend

    try:
        credits = get_sms_backend().balance()
    except Exception as error:
        return Check(
            "arkesel_key", "messages", "Arkesel accepts the API key", FAIL, str(error)[:200]
        )
    if credits is None:
        return Check(
            "arkesel_key", "messages", "Arkesel accepts the API key", WARN, "No balance returned"
        )
    return Check(
        "arkesel_key",
        "messages",
        "Arkesel accepts the API key",
        OK if credits > 500 else WARN,
        f"{credits:,} SMS credits",
        "" if credits > 500 else "Top up the Arkesel account.",
    )


def _probe_paystack() -> Check:
    import requests

    key = settings.PAYSTACK_SECRET_KEY
    if settings.PAYMENTS_GATEWAY != "paystack" or not key:
        return Check(
            "paystack_key", "payments", "Paystack accepts the secret key", WARN, "not in use"
        )
    try:
        answer = requests.get(
            f"{settings.PAYSTACK_API_URL}/balance",
            headers={"Authorization": f"Bearer {key}"},
            timeout=8,
        )
    except requests.RequestException as error:
        return Check(
            "paystack_key", "payments", "Paystack accepts the secret key", FAIL, str(error)[:200]
        )
    good = answer.status_code < 400
    return Check(
        "paystack_key",
        "payments",
        "Paystack accepts the secret key",
        OK if good else FAIL,
        "" if good else f"Paystack answered {answer.status_code}",
        "" if good else "Check PAYSTACK_SECRET_KEY.",
    )


def _probe_buckets() -> list[Check]:
    found = []
    if settings.BACKUP_STORAGE == "s3":
        try:
            from apps.backups import storage as backup_storage

            backup_storage.get_storage().exists("health/check")  # a HEAD: needs the keys
            found.append(Check("backup_bucket", "storage", "The backups bucket answers", OK))
        except Exception as error:
            found.append(
                Check(
                    "backup_bucket", "storage", "The backups bucket answers", FAIL, str(error)[:200]
                )
            )
    if settings.DOCUMENTS_STORAGE == "s3":
        try:
            from apps.documents import storage as documents

            store = documents.get_storage()
            store.put("health/check.txt", b"ok", "text/plain")
            store.delete("health/check.txt")
            found.append(Check("documents_bucket", "storage", "The uploads bucket takes files", OK))
        except Exception as error:
            found.append(
                Check(
                    "documents_bucket",
                    "storage",
                    "The uploads bucket takes files",
                    FAIL,
                    str(error)[:200],
                )
            )
    return found


# --- putting it together ---------------------------------------------------------------------


def run(*, probe: bool = False) -> list[Check]:
    checks: list[Check] = []
    for part in (_core, _database, _jobs, _messages, _payments, _storage, _monitoring, _platform):
        try:
            checks.extend(part())
        except Exception as error:  # one broken check mustn't hide the others
            checks.append(
                Check(
                    part.__name__.strip("_"),
                    part.__name__.strip("_"),
                    "This check ran",
                    FAIL,
                    str(error)[:200],
                )
            )
    if probe:
        checks.append(_probe_resend())
        checks.append(_probe_arkesel())
        checks.append(_probe_paystack())
        checks.extend(_probe_buckets())
    return checks


def report(*, probe: bool = False) -> dict:
    """For the console: grouped by area, with totals. Probes are cached for 5 minutes."""
    key = "health:report:probe" if probe else None
    found = cache.get(key) if key else None
    if found is None:
        checks = run(probe=probe)
        found = {
            "checked_at": timezone.now().isoformat(),
            "probed": probe,
            "release": settings.APP_RELEASE,
            "environment": settings.SENTRY_ENVIRONMENT,
            "totals": {s: sum(1 for c in checks if c.status == s) for s in (OK, WARN, FAIL)},
            "areas": [
                {
                    "key": area,
                    "label": label,
                    "checks": [asdict(c) for c in checks if c.area == area],
                }
                for area, label in AREAS.items()
                if any(c.area == area for c in checks)
            ],
        }
        if key:
            cache.set(key, found, PROBE_SECONDS)
    return found


def mark_beat() -> None:
    cache.set(BEAT_KEY, time.time(), 3600)
