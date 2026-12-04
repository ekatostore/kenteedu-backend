from apps.console import roles


def test_super_admin_can_do_everything():
    for permission in roles.ALL_PERMISSIONS:
        assert roles.has_permission(roles.SUPER_ADMIN, permission)


def test_only_super_admins_manage_the_team_and_settings():
    assert roles.roles_with(roles.TEAM_MANAGE) == [roles.SUPER_ADMIN]
    assert roles.roles_with(roles.SETTINGS_MANAGE) == [roles.SUPER_ADMIN]
    assert roles.roles_with(roles.AUDIT_VIEW_IP) == [roles.SUPER_ADMIN]


def test_onboarding_is_handled_by_admins_developers_and_support():
    assert set(roles.roles_with(roles.ONBOARDING_MANAGE)) == {
        roles.SUPER_ADMIN,
        roles.DEVELOPER,
        roles.SUPPORT,
    }
    assert roles.has_permission(roles.BILLING, roles.ONBOARDING_VIEW)
    assert not roles.has_permission(roles.BILLING, roles.ONBOARDING_MANAGE)


def test_every_role_permission_is_known():
    for info in roles.ROLES.values():
        assert info.permissions <= roles.ALL_PERMISSIONS


def test_unknown_roles_have_no_permissions():
    assert roles.permissions_for("intern") == frozenset()
    assert roles.role_label("intern") == "intern"
