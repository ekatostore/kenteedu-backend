"""The school API (only answers on a school's address: <slug>.<TENANT_ROOT_DOMAIN>)."""

from django.urls import path

from . import views as v

auth = [
    path("csrf/", v.CsrfView.as_view(), name="csrf"),
    path("school/", v.SchoolBrandView.as_view(), name="school"),
    path("sign-in/", v.SignInView.as_view(), name="sign-in"),
    path("two-step/verify/", v.TwoStepVerifyView.as_view(), name="two-step-verify"),
    path("two-step/resend/", v.TwoStepResendView.as_view(), name="two-step-resend"),
    path("code/request/", v.CodeRequestView.as_view(), name="code-request"),
    path("code/verify/", v.CodeVerifyView.as_view(), name="code-verify"),
    path("sign-out/", v.SignOutView.as_view(), name="sign-out"),
    path("invitation/inspect/", v.InvitationInspectView.as_view(), name="invitation-inspect"),
    path("invitation/accept/", v.InvitationAcceptView.as_view(), name="invitation-accept"),
    path("password-reset/", v.ResetRequestView.as_view(), name="reset-request"),
    path("password-reset/verify-code/", v.ResetVerifyCodeView.as_view(), name="reset-code"),
    path("password-reset/inspect/", v.ResetInspectView.as_view(), name="reset-inspect"),
    path("password-reset/check/", v.ResetCheckView.as_view(), name="reset-check"),
    path("password-reset/complete/", v.ResetCompleteView.as_view(), name="reset-complete"),
]

me = [
    path("", v.MeView.as_view(), name="me"),
    path("profile/", v.ProfileView.as_view(), name="profile"),
    path("password/", v.ChangePasswordView.as_view(), name="password"),
    path("password/check/", v.PasswordCheckView.as_view(), name="password-check"),
    path("two-step/", v.TwoStepView.as_view(), name="two-step"),
    path("two-step/sms/start/", v.TwoStepSmsStartView.as_view(), name="two-step-sms-start"),
    path("two-step/sms/confirm/", v.TwoStepSmsConfirmView.as_view(), name="two-step-sms-confirm"),
    path(
        "two-step/authenticator/start/",
        v.AuthenticatorStartView.as_view(),
        name="two-step-authenticator-start",
    ),
    path(
        "two-step/authenticator/confirm/",
        v.AuthenticatorConfirmView.as_view(),
        name="two-step-authenticator-confirm",
    ),
    path("two-step/disable/", v.TwoStepDisableView.as_view(), name="two-step-disable"),
    path("devices/", v.DeviceListView.as_view(), name="devices"),
    path("devices/sign-out-others/", v.SignOutOthersView.as_view(), name="devices-sign-out-others"),
    path("devices/<int:device_id>/", v.DeviceDetailView.as_view(), name="device"),
]

settings_ = [
    path("users/", v.UserListView.as_view(), name="users"),
    path("users/stats/", v.UserStatsView.as_view(), name="user-stats"),
    path("users/invitations/", v.InviteView.as_view(), name="user-invite"),
    path("users/invitations/bulk/", v.BulkInviteView.as_view(), name="user-invite-bulk"),
    path("users/bulk/", v.BulkUserActionView.as_view(), name="user-bulk"),
    path("users/<uuid:account_id>/", v.UserDetailView.as_view(), name="user"),
    path("users/<uuid:account_id>/suspend/", v.SuspendUserView.as_view(), name="user-suspend"),
    path(
        "users/<uuid:account_id>/reactivate/",
        v.ReactivateUserView.as_view(),
        name="user-reactivate",
    ),
    path(
        "users/<uuid:account_id>/reset-password/",
        v.ResetUserPasswordView.as_view(),
        name="user-reset-password",
    ),
    path(
        "users/<uuid:account_id>/reset-two-step/",
        v.ResetUserTwoStepView.as_view(),
        name="user-reset-two-step",
    ),
    path(
        "users/<uuid:account_id>/resend-invitation/",
        v.ResendInvitationView.as_view(),
        name="user-resend-invitation",
    ),
    path("roles/", v.RoleListView.as_view(), name="roles"),
    path("roles/catalogue/", v.CatalogueView.as_view(), name="role-catalogue"),
    path("roles/<slug:key>/", v.RoleDetailView.as_view(), name="role"),
]
