from django.urls import path

from . import views

urlpatterns = [
    path("api/v1/ai/bots", views.BotListView.as_view(), name="ai-bots"),
    path("api/v1/ai/tasks", views.TaskListView.as_view(), name="ai-tasks"),
    path(
        "api/v1/ai/tasks/<uuid:uuid>",
        views.TaskDetailView.as_view(),
        name="ai-task-detail",
    ),
    path(
        "api/v1/ai/tasks/<uuid:uuid>/content",
        views.TaskContentView.as_view(),
        name="ai-task-content",
    ),
    path("api/v1/ai/memories", views.MemoryListView.as_view(), name="ai-memories"),
    path(
        "api/v1/ai/memories/<uuid:uuid>",
        views.MemoryDetailView.as_view(),
        name="ai-memory-detail",
    ),
]
