from django.urls import path

from . import views as v

urlpatterns = [
    # Notifications (07/03)
    path("notifications/", v.NotificationListView.as_view(), name="notifications"),
    path("notifications/counts/", v.NotificationCountView.as_view(), name="notification-counts"),
    path("notifications/read-all/", v.NotificationReadAllView.as_view(), name="read-all"),
    path("notifications/preferences/", v.PreferencesView.as_view(), name="preferences"),
    path("notifications/push/", v.PushView.as_view(), name="push"),
    path("notifications/push/test/", v.PushTestView.as_view(), name="push-test"),
    path(
        "notifications/<uuid:notification_id>/read/",
        v.NotificationReadView.as_view(),
        name="notification-read",
    ),
    # Files for announcements and chat
    path("attachments/", v.AttachmentUploadView.as_view(), name="attachments"),
    # Announcements (07/01, 07/02)
    path("announcements/", v.AnnouncementListView.as_view(), name="announcements"),
    path("announcements/side/", v.AnnouncementSideView.as_view(), name="announcements-side"),
    path(
        "announcements/options/", v.AnnouncementOptionsView.as_view(), name="announcements-options"
    ),
    path("announcements/estimate/", v.EstimateView.as_view(), name="announcements-estimate"),
    path(
        "announcements/<uuid:announcement_id>/",
        v.AnnouncementDetailView.as_view(),
        name="announcement",
    ),
    path(
        "announcements/<uuid:announcement_id>/read/",
        v.AnnouncementReadView.as_view(),
        name="announcement-read",
    ),
    path(
        "announcements/<uuid:announcement_id>/attachment/",
        v.AnnouncementAttachmentView.as_view(),
        name="announcement-attachment",
    ),
    # Message templates (07/06)
    path("message-templates/", v.TemplateListView.as_view(), name="templates"),
    path("message-templates/preview/", v.TemplatePreviewView.as_view(), name="template-preview"),
    path("message-templates/<uuid:template_id>/", v.TemplateDetailView.as_view(), name="template"),
    path(
        "message-templates/<uuid:template_id>/test/",
        v.TemplateTestView.as_view(),
        name="template-test",
    ),
    # Messages & chat (07/04, 07/05)
    path("messages/", v.ConversationListView.as_view(), name="conversations"),
    path("messages/contacts/", v.ContactsView.as_view(), name="contacts"),
    path("messages/quick-groups/", v.QuickGroupsView.as_view(), name="quick-groups"),
    # C1: search, my chat privacy, the school's chat settings, reported messages
    path("messages/search/", v.MessageSearchView.as_view(), name="message-search"),
    path("messages/preferences/", v.ChatPreferenceView.as_view(), name="chat-preferences"),
    path("messages/settings/", v.ChatSettingsView.as_view(), name="chat-settings"),
    path("messages/reports/", v.ReportListView.as_view(), name="message-reports"),
    path(
        "messages/reports/<uuid:report_id>/",
        v.ReportDetailView.as_view(),
        name="message-report",
    ),
    path("messages/<uuid:conversation_id>/", v.ConversationView.as_view(), name="conversation"),
    path(
        "messages/<uuid:conversation_id>/read/",
        v.ConversationReadView.as_view(),
        name="conversation-read",
    ),
    path(
        "messages/<uuid:conversation_id>/settings/",
        v.ConversationSettingsView.as_view(),
        name="conversation-settings",
    ),
    path(
        "messages/<uuid:conversation_id>/request/",
        v.RequestAnswerView.as_view(),
        name="conversation-request",
    ),
    path("messages/<uuid:conversation_id>/pin/", v.PinView.as_view(), name="conversation-pin"),
    path(
        "messages/<uuid:conversation_id>/presence/",
        v.PresenceView.as_view(),
        name="conversation-presence",
    ),
    path(
        "messages/<uuid:conversation_id>/search/",
        v.ConversationSearchView.as_view(),
        name="conversation-search",
    ),
    path(
        "messages/<uuid:conversation_id>/messages/<uuid:message_id>/",
        v.MessageView.as_view(),
        name="message",
    ),
    path(
        "messages/<uuid:conversation_id>/messages/<uuid:message_id>/reactions/",
        v.ReactionView.as_view(),
        name="message-reactions",
    ),
    path(
        "messages/<uuid:conversation_id>/messages/<uuid:message_id>/forward/",
        v.ForwardView.as_view(),
        name="message-forward",
    ),
    path(
        "messages/<uuid:conversation_id>/messages/<uuid:message_id>/report/",
        v.ReportMessageView.as_view(),
        name="message-report-create",
    ),
    path("messages/<uuid:conversation_id>/people/", v.PeopleView.as_view(), name="people"),
    path(
        "messages/<uuid:conversation_id>/people/<uuid:account_id>/",
        v.PersonView.as_view(),
        name="person",
    ),
    path(
        "messages/<uuid:conversation_id>/messages/<uuid:message_id>/attachment/",
        v.MessageAttachmentView.as_view(),
        name="message-attachment",
    ),
]
