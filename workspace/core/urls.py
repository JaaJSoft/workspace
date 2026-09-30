from django.urls import path

from workspace.core.views.activity import (
    ActivityDailyCountsView,
    ActivityEventListView,
    ActivitySourceListView,
    ActivityStatsView,
)
from workspace.core.views.changelog import changelog_partial
from workspace.core.views.csp_report import CspReportView
from workspace.core.views.email import EmailBounceWebhookView, unsubscribe
from workspace.core.views.i18n import WorkspaceJavaScriptCatalog
from workspace.core.views.incoming import incoming
from workspace.core.views.modules import CommandListView, ModulesView
from workspace.core.views.offline import offline_page
from workspace.core.views.search import UnifiedSearchView
from workspace.core.views.sse import StreamView, stream_snapshot

urlpatterns = [
    path("api/v1/modules", ModulesView.as_view(), name="modules-list"),
    path("api/v1/commands", CommandListView.as_view(), name="commands-list"),
    path("api/v1/search", UnifiedSearchView.as_view(), name="unified-search"),
    path("api/v1/stream", StreamView.as_view(), name="global-sse-stream"),
    path("api/v1/stream/snapshot", stream_snapshot, name="sse-stream-snapshot"),
    path(
        "api/v1/activity/events",
        ActivityEventListView.as_view(),
        name="activity-events",
    ),
    path(
        "api/v1/activity/sources",
        ActivitySourceListView.as_view(),
        name="activity-sources",
    ),
    path(
        "api/v1/activity/daily-counts",
        ActivityDailyCountsView.as_view(),
        name="activity-daily-counts",
    ),
    path("api/v1/activity/stats", ActivityStatsView.as_view(), name="activity-stats"),
    path("api/v1/csp-report", CspReportView.as_view(), name="csp-report"),
    path(
        "api/v1/email/bounces",
        EmailBounceWebhookView.as_view(),
        name="email-bounce-webhook",
    ),
    path("email/unsubscribe/<str:token>", unsubscribe, name="email-unsubscribe"),
    path("changelog", changelog_partial, name="changelog-partial"),
    path("offline", offline_page, name="offline"),
    path("incoming", incoming, name="incoming"),
    path(
        "i18n/<str:language>",
        WorkspaceJavaScriptCatalog.as_view(),
        name="javascript-catalog",
    ),
]
