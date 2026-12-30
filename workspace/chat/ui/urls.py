from django.urls import path

from . import views

app_name = "chat_ui"

urlpatterns = [
    path("", views.chat_view, name="index"),
    path("/<uuid:conversation_uuid>", views.chat_view, name="conversation"),
    path("/conversations", views.conversation_list_view, name="conversation_list"),
    path(
        "/conversations/items",
        views.conversation_items_view,
        name="conversation_items",
    ),
    path(
        "/<uuid:conversation_uuid>/messages",
        views.conversation_messages_view,
        name="conversation_messages",
    ),
    path(
        "/<uuid:conversation_uuid>/messages/<uuid:message_uuid>",
        views.answer_view,
        name="answer",
    ),
    path(
        "/<uuid:conversation_uuid>/messages/<uuid:message_uuid>/readers",
        views.message_readers_view,
        name="message_readers",
    ),
    path(
        "/threads/<uuid:root_uuid>/messages",
        views.thread_messages_view,
        name="thread_messages",
    ),
    path(
        "/view-attachment/<uuid:attachment_uuid>",
        views.view_attachment,
        name="view_attachment",
    ),
    path(
        "/attachment-previews",
        views.attachment_previews,
        name="attachment_previews",
    ),
]
