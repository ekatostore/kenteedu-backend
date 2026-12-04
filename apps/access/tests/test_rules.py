"""Pure rules: no database."""

import pytest

from apps.access import devices, passwords, permissions
from apps.core.identifiers import parse_identifier


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("A.Owusu@Northbridge.edu.gh ", "email", "a.owusu@northbridge.edu.gh"),
        ("024 813 5520", "phone", "+233248135520"),
        ("+233 20 118 4432", "phone", "+233201184432"),
    ],
)
def test_identifiers(text, kind, value):
    parsed = parse_identifier(text)
    assert (parsed.kind, parsed.value) == (kind, value)


@pytest.mark.parametrize("text", ["", "   ", "ama@", "12345", "ama owusu"])
def test_bad_identifiers(text):
    assert parse_identifier(text) is None


def test_password_rules():
    assert passwords.check("short1!") == {"length": False, "number": True, "symbol": True}
    assert passwords.check("Northbridge2026!") == {"length": True, "number": True, "symbol": True}
    assert passwords.problems("northbridgeacademy") == [
        "Add a number.",
        "Add a symbol, like ! or #.",
    ]
    assert passwords.strength("") == 0
    assert passwords.strength("Northbridge2026!") == 4


@pytest.mark.parametrize(
    ("ua", "label"),
    [
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0 Safari/537.36",
            "Chrome on Windows",
        ),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
            "Safari on iPhone",
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/131.0 Safari/537.36 Edg/131.0",
            "Edge on Windows",
        ),
        ("KenteEdu/1.2 (Android 14; Pixel 8)", "School app on Android"),
        ("", "Unknown device"),
    ],
)
def test_device_labels(ua, label):
    assert devices.describe(ua) == label


def test_permissions_are_tidied():
    clean = permissions.normalise(
        {"students": ["export", "view"], "attendance": ["edit"], "library": []}
    )
    assert clean == {"students": ["view", "export"], "attendance": ["view", "edit"]}


@pytest.mark.parametrize(
    "raw",
    [{"spaceships": ["view"]}, {"settings": ["delete"]}, {"students": "view"}, ["students"]],
)
def test_bad_permissions(raw):
    with pytest.raises(permissions.InvalidPermissions):
        permissions.normalise(raw)


def test_turned_off_modules_dont_count_but_are_kept():
    teacher = next(r for r in permissions.DEFAULT_ROLES if r.key == "teacher")
    assert "library" in teacher.permissions
    assert "library" not in permissions.effective(teacher.permissions, set())
    assert permissions.allows(teacher.permissions, "library", "view", {"library"})
    assert not permissions.allows(teacher.permissions, "library", "view", set())
    assert permissions.allows(teacher.permissions, "students", "export", set())
    assert not permissions.allows(teacher.permissions, "students", "delete", set())


def test_default_roles_fit_the_catalogue():
    for role in permissions.DEFAULT_ROLES:
        assert permissions.normalise(role.permissions) == role.permissions
        assert role.data_scope in permissions.DATA_SCOPES
        assert role.kind in permissions.KINDS
        if role.module:
            assert role.module in {m.optional for m in permissions.MODULES if m.optional}
    admin = next(r for r in permissions.DEFAULT_ROLES if r.key == "school_admin")
    assert admin.permissions == permissions.full()


def test_personal_permission_tweaks():
    base = {"students": ["view", "export"], "timetable": ["view"]}
    assert permissions.combine(
        base, {"timetable": ["edit"], "fees": ["view"]}, {"students": ["export"]}
    ) == {
        "students": ["view"],
        "timetable": ["view", "edit"],
        "fees": ["view"],
    }
    assert permissions.combine(base, {}, {"timetable": ["view"]}) == {
        "students": ["view", "export"]
    }
