import pytest
from django.test import RequestFactory

from apps.tenancy.context import current_school_database, use_school_database
from apps.tenancy.middleware import TenantMiddleware
from apps.tenancy.router import SchoolDatabaseNotSelected, TenantRouter


class FakeMeta:
    def __init__(self, app_label):
        self.app_label = app_label


class FakeModel:
    def __init__(self, app_label):
        self._meta = FakeMeta(app_label)


@pytest.fixture
def router(settings):
    settings.TENANT_APP_LABELS = {"students"}
    return TenantRouter()


def test_platform_apps_always_use_the_platform_database(router):
    assert router.db_for_write(FakeModel("onboarding")) == "default"
    with use_school_database("school_northbridge"):
        assert router.db_for_read(FakeModel("onboarding")) == "default"


def test_shared_apps_follow_the_current_school(router):
    assert router.db_for_read(FakeModel("accounts")) == "default"
    with use_school_database("school_northbridge"):
        assert router.db_for_read(FakeModel("accounts")) == "school_northbridge"
    assert current_school_database() is None


def test_school_apps_need_a_school(router):
    with pytest.raises(SchoolDatabaseNotSelected):
        router.db_for_read(FakeModel("students"))
    with use_school_database("school_temahills"):
        assert router.db_for_write(FakeModel("students")) == "school_temahills"


def test_migrations_go_to_the_right_databases(router):
    assert router.allow_migrate("default", "onboarding")
    assert router.allow_migrate("default", "accounts")
    assert not router.allow_migrate("default", "students")
    assert router.allow_migrate("school_x", "students")
    assert router.allow_migrate("school_x", "accounts")
    assert not router.allow_migrate("school_x", "onboarding")
    assert not router.allow_migrate("school_x", "admin")


@pytest.mark.django_db
def test_middleware_reads_the_school_from_the_address(settings):
    import json

    settings.TENANT_ROOT_DOMAIN = "example.test"
    seen = {}

    def view(request):
        seen["slug"] = request.school_slug
        return None

    middleware = TenantMiddleware(view)
    response = middleware(RequestFactory().get("/", HTTP_HOST="northbridge.example.test"))
    assert response.status_code == 404  # no such school yet
    assert json.loads(response.content)["code"] == "school_not_found"
    middleware(RequestFactory().get("/", HTTP_HOST="api.example.test"))
    assert seen["slug"] is None


def test_a_restored_platform_database_is_migrated_like_the_platform(router):
    # apps.backups restores platform backups through aliases with this prefix.
    assert router.allow_migrate("platform_restore_drill_7", "onboarding")
    assert not router.allow_migrate("platform_restore_drill_7", "students")
