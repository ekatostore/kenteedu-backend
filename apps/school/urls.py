from django.urls import path

from apps.audit import school_views as audit

from . import settings_views as sv
from . import views as v

settings_ = [
    path("general/", v.GeneralView.as_view(), name="general"),
    path("modules/", v.ModulesView.as_view(), name="modules"),
    path("logo/", v.LogoUploadView.as_view(), name="logo-upload"),
    path("audit-log/", audit.SchoolAuditLogView.as_view(), name="audit-log"),
    path("audit-log/people/", audit.SchoolAuditPeopleView.as_view(), name="audit-log-people"),
    path("audit-log/export/", audit.SchoolAuditExportView.as_view(), name="audit-log-export"),
    path("recycle-bin/", sv.RecycleBinView.as_view(), name="recycle-bin"),
    path("recycle-bin/restore/", sv.RecycleBinRestoreView.as_view(), name="recycle-bin-restore"),
    path("recycle-bin/purge/", sv.RecycleBinPurgeView.as_view(), name="recycle-bin-purge"),
    path("integrations/", sv.IntegrationsView.as_view(), name="integrations"),
    path("integrations/test-sms/", sv.TestSmsView.as_view(), name="integrations-test-sms"),
    path("integrations/sms-sender/", sv.SmsSenderView.as_view(), name="sms-sender"),
    path(
        "integrations/sms-sender/request/",
        sv.SmsSenderRequestView.as_view(),
        name="sms-sender-request",
    ),
    path(
        "integrations/sms-sender/current/",
        sv.SmsSenderCurrentView.as_view(),
        name="sms-sender-current",
    ),
    path("integrations/payments/", sv.OnlinePaymentsView.as_view(), name="online-payments"),
    path(
        "integrations/payments/banks/", sv.PaymentBanksView.as_view(), name="online-payment-banks"
    ),
]

setup = [
    path("", v.SetupView.as_view(), name="state"),
    path("profile/", v.SetupProfileView.as_view(), name="profile"),
    path("academic-year/", v.SetupAcademicYearView.as_view(), name="academic-year"),
    path("modules/", v.SetupModulesView.as_view(), name="modules"),
    path("classes/", v.SetupClassesView.as_view(), name="classes"),
    path("team/", v.SetupTeamView.as_view(), name="team"),
    path("review/", v.SetupReviewView.as_view(), name="review"),
    path("launch/", v.LaunchView.as_view(), name="launch"),
]

school = [
    path("logo/", v.LogoView.as_view(), name="logo"),
]
