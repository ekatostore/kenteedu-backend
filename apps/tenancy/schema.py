"""Is a school database up to date? Compare a fingerprint of the latest migrations of every
app that lives in school databases with the one recorded when the school was migrated."""

import hashlib
from functools import lru_cache

from django.conf import settings
from django.db.migrations.loader import MigrationLoader


def _lives_in_school_databases(app_label: str) -> bool:
    return app_label in settings.TENANT_APP_LABELS or app_label in settings.SHARED_APP_LABELS


@lru_cache(maxsize=1)
def current_fingerprint() -> str:
    loader = MigrationLoader(None, ignore_no_migrations=True, load=True)
    leaves = sorted(
        f"{app}.{name}"
        for app, name in loader.graph.leaf_nodes()
        if _lives_in_school_databases(app)
    )
    return hashlib.sha256("|".join(leaves).encode()).hexdigest()[:16]


def current_release() -> str:
    return settings.APP_RELEASE


def is_up_to_date(school) -> bool:
    return bool(school.schema_fingerprint) and school.schema_fingerprint == current_fingerprint()
