from django.urls import path

from . import views

urlpatterns = [
    path(
        "api/v1/notes/journal-entries",
        views.JournalEntryListView.as_view(),
        name="notes-journal-entries",
    ),
]
