from django.urls import path

from . import views

PARTICIPANT = "api/v1/calls/participants/<uuid:uuid>"

urlpatterns = [
    path("api/v1/calls", views.CallListView.as_view(), name="calls"),
    path(
        "api/v1/calls/ice-servers",
        views.IceServerListView.as_view(),
        name="call-ice-servers",
    ),
    path(
        "api/v1/calls/diagnostic-signal",
        views.DiagnosticSignalView.as_view(),
        name="call-diagnostic-signal",
    ),
    path(
        "api/v1/calls/<uuid:uuid>", views.CallDetailView.as_view(), name="call-detail"
    ),
    path(
        "api/v1/calls/<uuid:call_uuid>/participants",
        views.ParticipantListView.as_view(),
        name="call-participants",
    ),
    path(PARTICIPANT, views.ParticipantDetailView.as_view(), name="call-participant"),
    path(
        f"{PARTICIPANT}/heartbeat", views.HeartbeatView.as_view(), name="call-heartbeat"
    ),
    path(f"{PARTICIPANT}/signal", views.SignalView.as_view(), name="call-signal"),
    path(f"{PARTICIPANT}/say", views.SayView.as_view(), name="call-say"),
]
