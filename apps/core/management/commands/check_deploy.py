"""Before going live (and after changing settings): is this deployment ready?

    python manage.py check_deploy            # settings, database, Redis, beat (quick)
    python manage.py check_deploy --probe    # also asks Resend, Arkesel, Paystack and the buckets

Exits with 1 when anything must be fixed, so a deploy script can stop on it. The console's
Settings → System health shows the same checks (apps/core/readiness.py).
"""

from django.core.management.base import BaseCommand

from apps.core import readiness

MARKS = {readiness.OK: "✓", readiness.WARN: "!", readiness.FAIL: "✗"}


class Command(BaseCommand):
    help = "Check settings and services before going live."

    def add_arguments(self, parser):
        parser.add_argument(
            "--probe", action="store_true", help="Also try the keys with each provider."
        )

    def handle(self, *args, probe: bool, **options):
        checks = readiness.run(probe=probe)
        style = {
            readiness.OK: self.style.SUCCESS,
            readiness.WARN: self.style.WARNING,
            readiness.FAIL: self.style.ERROR,
        }
        for area, label in readiness.AREAS.items():
            rows = [c for c in checks if c.area == area]
            if not rows:
                continue
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{label}"))
            for check in rows:
                line = f"  {MARKS[check.status]} {check.label}"
                if check.detail:
                    line += f" — {check.detail}"
                self.stdout.write(style[check.status](line))
                if check.fix and check.status != readiness.OK:
                    self.stdout.write(f"      → {check.fix}")
        totals = {s: sum(1 for c in checks if c.status == s) for s in MARKS}
        summary = (
            f"\n{totals[readiness.OK]} ok · {totals[readiness.WARN]} to look at · "
            f"{totals[readiness.FAIL]} to fix"
        )
        if totals[readiness.FAIL]:
            self.stdout.write(self.style.ERROR(summary))
            raise SystemExit(1)
        self.stdout.write(
            self.style.SUCCESS(summary + (" — ready." if not totals[readiness.WARN] else ""))
        )
