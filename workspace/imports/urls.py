from django.urls import path

from . import views

urlpatterns = [
    path(
        "api/v1/imports/providers",
        views.ProviderListView.as_view(),
        name="imports-providers",
    ),
    path(
        "api/v1/imports/connections",
        views.ConnectionListView.as_view(),
        name="imports-connections",
    ),
    path(
        "api/v1/imports/connections/<uuid:uuid>",
        views.ConnectionDetailView.as_view(),
        name="imports-connection-detail",
    ),
    path(
        "api/v1/imports/connections/<uuid:uuid>/test",
        views.ConnectionTestView.as_view(),
        name="imports-connection-test",
    ),
    path(
        "api/v1/imports/connections/<uuid:connection_uuid>/entries",
        views.ConnectionEntriesView.as_view(),
        name="imports-connection-entries",
    ),
    path(
        "api/v1/imports/connections/<uuid:connection_uuid>/address-books",
        views.ConnectionAddressBooksView.as_view(),
        name="imports-connection-address-books",
    ),
    path(
        "api/v1/imports/login-flows",
        views.LoginFlowListView.as_view(),
        name="imports-login-flows",
    ),
    path(
        "api/v1/imports/login-flows/<uuid:uuid>",
        views.LoginFlowDetailView.as_view(),
        name="imports-login-flow-detail",
    ),
    path("api/v1/imports/jobs", views.JobListView.as_view(), name="imports-jobs"),
    path(
        "api/v1/imports/jobs/<uuid:uuid>",
        views.JobDetailView.as_view(),
        name="imports-job-detail",
    ),
    path(
        "api/v1/imports/jobs/<uuid:job_uuid>/items",
        views.JobItemsView.as_view(),
        name="imports-job-items",
    ),
    path(
        "api/v1/imports/jobs/<uuid:uuid>/cancel",
        views.JobCancelView.as_view(),
        name="imports-job-cancel",
    ),
    path(
        "api/v1/imports/jobs/<uuid:uuid>/retry",
        views.JobRetryView.as_view(),
        name="imports-job-retry",
    ),
]
