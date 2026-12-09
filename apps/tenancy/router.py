from django.conf import settings

from .context import current_school_database

PLATFORM_DB = "default"
PLATFORM_RESTORE_PREFIX = "platform_restore"


class SchoolDatabaseNotSelected(RuntimeError):
    pass


class TenantRouter:
    def _db_for(self, app_label: str) -> str | None:
        school_db = current_school_database()
        if app_label in settings.PLATFORM_APP_LABELS:
            return PLATFORM_DB
        if app_label in settings.TENANT_APP_LABELS:
            if school_db is None:
                raise SchoolDatabaseNotSelected(
                    f"'{app_label}' data lives in a school database; wrap the code in "
                    "use_school_database(alias)."
                )
            return school_db
        if app_label in settings.SHARED_APP_LABELS:
            return school_db or PLATFORM_DB
        return None

    def db_for_read(self, model, **hints):
        return self._db_for(model._meta.app_label)

    def db_for_write(self, model, **hints):
        return self._db_for(model._meta.app_label)

    def allow_relation(self, obj1, obj2, **hints):
        return obj1._state.db == obj2._state.db

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label in settings.SHARED_APP_LABELS:
            return True
        if db == PLATFORM_DB or db.startswith(PLATFORM_RESTORE_PREFIX):
            return app_label not in settings.TENANT_APP_LABELS
        return app_label in settings.TENANT_APP_LABELS
