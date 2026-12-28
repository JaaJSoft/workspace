from django.urls import path

from . import views

app_name = "calls_ui"

urlpatterns = [
    path("/<slug:source_type>/<uuid:source_uuid>", views.call_page, name="call"),
]
