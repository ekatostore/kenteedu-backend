import pytest

pytestmark = pytest.mark.django_db


def test_health(client):
    response = client.get("/api/health/")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_checks_the_database(client):
    response = client.get("/api/health/ready/")
    assert response.status_code == 200
    assert response.json()["database"] == "up"


def test_unknown_api_paths_return_json(client):
    response = client.get("/api/v1/nothing-here/")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_wrong_method_uses_the_error_format(api_client):
    response = api_client.get("/api/v1/contact/messages/")
    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
    assert response.json()["detail"]


def test_malformed_json_uses_the_error_format(api_client):
    response = api_client.post(
        "/api/v1/contact/messages/", data="{not json", content_type="application/json"
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_openapi_schema_lists_the_public_endpoints(client):
    response = client.get("/api/schema/?format=json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/onboarding/requests/" in paths
    assert "/api/v1/contact/messages/" in paths


def test_cors_allows_the_marketing_site_without_cookies(client, settings):
    """The website's forms need no session, so cross-origin calls never carry cookies
    (security review, 3 Dec 2026)."""
    settings.CORS_ALLOWED_ORIGINS = ["https://www.example.test"]
    response = client.options(
        "/api/v1/onboarding/requests/",
        HTTP_ORIGIN="https://www.example.test",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type",
    )
    assert response.status_code == 200
    assert response["Access-Control-Allow-Origin"] == "https://www.example.test"
    assert "Access-Control-Allow-Credentials" not in response


def test_cors_ignores_other_sites(client):
    response = client.options(
        "/api/v1/onboarding/requests/",
        HTTP_ORIGIN="https://evil.example.com",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
    )
    assert "Access-Control-Allow-Origin" not in response


def test_api_answers_are_never_stored_and_cannot_run(client):
    """Security review, 3 Dec 2026 (apps/core/middleware.py)."""
    response = client.get("/api/health/")
    assert "no-store" in response["Cache-Control"]  # never_cache's longer header is fine too
    assert response["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert response["X-Content-Type-Options"] == "nosniff"


def test_the_django_admin_is_off_unless_asked_for(client):
    assert client.get("/admin/login/").status_code == 404
