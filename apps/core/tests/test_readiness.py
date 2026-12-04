"""The deploy checks (check_deploy, Settings → System health) and Sentry's scrubbing."""

import pytest
from django.core.management import call_command

from apps.core import readiness
from config.monitoring import scrub, scrub_url

pytestmark = pytest.mark.django_db


def test_every_check_runs_and_says_what_to_do():
    checks = readiness.run()
    keys = {c.key for c in checks}
    assert {
        "secret_key",
        "database",
        "redis",
        "email",
        "sms",
        "backups",
        "sentry",
        "super_admin",
    } <= keys
    assert all(c.status in (readiness.OK, readiness.WARN, readiness.FAIL) for c in checks)
    assert not [c for c in checks if c.label == "This check ran"]  # none crashed
    failing = [c for c in checks if c.status == readiness.FAIL]
    assert failing and all(c.fix for c in failing if c.key not in ("migrations", "database"))
    # The test settings use the terminal and memory backends: not ready for schools.
    assert {c.key: c.status for c in checks}["sms"] == readiness.FAIL


def test_the_command_exits_with_1_when_something_must_be_fixed(capsys):
    with pytest.raises(SystemExit) as stopped:
        call_command("check_deploy")
    assert stopped.value.code == 1
    assert "to fix" in capsys.readouterr().out


def test_the_console_page(make_staff, console):
    readiness.mark_beat()
    client, _ = console("super_admin")
    report = client.get("/api/v1/console/system/health/").json()
    assert report["totals"]["fail"] >= 1
    assert report["areas"][0]["key"] == "core"
    jobs = next(a for a in report["areas"] if a["key"] == "jobs")
    assert {c["key"]: c["status"] for c in jobs["checks"]}["beat"] == readiness.OK
    billing, _ = console("billing")
    assert billing.get("/api/v1/console/system/health/").status_code == 403


def test_sentry_never_gets_tokens_or_cookies():
    assert (
        scrub_url("/reset-password?token=abc&next=/x") == "/reset-password?token=[removed]&next=/x"
    )
    assert (
        scrub_url("https://a.test/support/enter?ticket=xyz")
        == "https://a.test/support/enter?ticket=[removed]"
    )
    event = scrub(
        {
            "request": {
                "url": "https://a.test/?token=secret",
                "cookies": {"sessionid": "s"},
                "data": {"password": "p"},
                "headers": {"Cookie": "x", "User-Agent": "UA", "X-CSRFToken": "t"},
            },
            "user": {"email": "a@b.test", "ip_address": "1.2.3.4"},
            "breadcrumbs": {"values": [{"data": {"url": "/accept-invitation?token=t"}}]},
        }
    )
    assert event["request"]["url"].endswith("token=[removed]")
    assert "cookies" not in event["request"] and "data" not in event["request"]
    assert event["request"]["headers"] == {"User-Agent": "UA"}
    assert "user" not in event
    assert event["breadcrumbs"]["values"][0]["data"]["url"].endswith("token=[removed]")
