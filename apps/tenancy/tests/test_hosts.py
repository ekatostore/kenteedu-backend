import pytest

from apps.tenancy.hosts import is_school_slug, school_slug_from_host


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("northbridge.kenteedu.com", "northbridge"),
        ("Northbridge.KenteEdu.com:443", "northbridge"),
        ("tema-hills.kenteedu.com.", "tema-hills"),
        ("kenteedu.com", None),
        ("www.kenteedu.com", None),
        ("api.kenteedu.com", None),
        ("a.b.kenteedu.com", None),
        ("northbridge.example.com", None),
        ("evilkenteedu.com", None),
        ("-bad.kenteedu.com", None),
        ("[::1]:8000", None),
    ],
)
def test_school_slug_from_host(host, expected):
    assert school_slug_from_host(host, "kenteedu.com") == expected


def test_local_development_addresses():
    assert school_slug_from_host("northbridge.localhost:8000", "localhost") == "northbridge"
    assert school_slug_from_host("localhost:8000", "localhost") is None


def test_slug_rules_match_the_frontend():
    assert is_school_slug("ab")
    assert not is_school_slug("a")
    assert not is_school_slug("a" * 41)
    assert not is_school_slug("admin")
    assert not is_school_slug("ends-")
