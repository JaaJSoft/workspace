from django.urls import path

from .views import (
    attachments,
    avatar,
    calls,
    conversations,
    goals,
    messages,
    scheduled,
)

CONVERSATIONS = "api/v1/chat/conversations"
CONVERSATION = f"{CONVERSATIONS}/<uuid:uuid>"
# The same conversation, as the parent of what the path goes on to name.
IN_CONVERSATION = f"{CONVERSATIONS}/<uuid:conversation_uuid>"
MESSAGE = "api/v1/chat/messages/<uuid:uuid>"
ATTACHMENT = "api/v1/chat/attachments/<uuid:uuid>"

urlpatterns = [
    # Conversations
    path(
        CONVERSATIONS,
        conversations.ConversationListView.as_view(),
        name="chat-conversations",
    ),
    path(
        f"{CONVERSATIONS}/reorder",
        conversations.ConversationReorderView.as_view(),
        name="chat-conversation-reorder",
    ),
    path(
        CONVERSATION,
        conversations.ConversationDetailView.as_view(),
        name="chat-conversation-detail",
    ),
    path(
        f"{CONVERSATION}/pin",
        conversations.ConversationPinView.as_view(),
        name="chat-conversation-pin",
    ),
    path(
        f"{CONVERSATION}/read",
        conversations.ConversationReadView.as_view(),
        name="chat-conversation-read",
    ),
    path(
        f"{CONVERSATION}/typing",
        conversations.TypingIndicatorView.as_view(),
        name="chat-typing",
    ),
    path(
        f"{CONVERSATION}/cancel-reply",
        conversations.CancelReplyView.as_view(),
        name="chat-cancel-reply",
    ),
    path(
        f"{CONVERSATION}/regenerate-title",
        conversations.RegenerateTitleView.as_view(),
        name="chat-conversation-regenerate-title",
    ),
    path(
        f"{IN_CONVERSATION}/stats",
        conversations.ConversationStatsView.as_view(),
        name="chat-conversation-stats",
    ),
    path(
        f"{IN_CONVERSATION}/avatar",
        avatar.ConversationAvatarView.as_view(),
        name="chat-conversation-avatar",
    ),
    path(
        f"{IN_CONVERSATION}/members",
        conversations.MemberListView.as_view(),
        name="chat-conversation-members",
    ),
    path(
        f"{IN_CONVERSATION}/members/<int:user_id>",
        conversations.MemberDetailView.as_view(),
        name="chat-conversation-member-detail",
    ),
    path(
        "api/v1/chat/unread-counts",
        conversations.UnreadCountsView.as_view(),
        name="chat-unread-counts",
    ),
    # Messages
    path(
        f"{IN_CONVERSATION}/messages",
        messages.MessageListView.as_view(),
        name="chat-messages",
    ),
    path(MESSAGE, messages.MessageDetailView.as_view(), name="chat-message-detail"),
    path(
        f"{MESSAGE}/readers",
        messages.MessageReadersView.as_view(),
        name="chat-message-readers",
    ),
    path(
        f"{MESSAGE}/reactions/<str:emoji>",
        messages.ReactionView.as_view(),
        name="chat-message-reaction",
    ),
    path(f"{MESSAGE}/pin", messages.MessagePinView.as_view(), name="chat-message-pin"),
    path(
        f"{MESSAGE}/answer",
        messages.MessageAnswerView.as_view(),
        name="chat-message-answer",
    ),
    path(
        f"{MESSAGE}/retry",
        messages.MessageRetryView.as_view(),
        name="chat-message-retry",
    ),
    path(
        "api/v1/chat/threads/<uuid:uuid>/read",
        messages.ThreadReadView.as_view(),
        name="chat-thread-read",
    ),
    # Attachments
    path(
        f"{IN_CONVERSATION}/attachments",
        attachments.AttachmentListView.as_view(),
        name="chat-conversation-attachments",
    ),
    path(
        ATTACHMENT,
        attachments.AttachmentDetailView.as_view(),
        name="chat-attachment-detail",
    ),
    path(
        f"{ATTACHMENT}/content",
        attachments.AttachmentContentView.as_view(),
        name="chat-attachment-content",
    ),
    path(
        f"{ATTACHMENT}/download",
        attachments.AttachmentDownloadView.as_view(),
        name="chat-attachment-download",
    ),
    path(
        f"{ATTACHMENT}/save-to-files",
        attachments.AttachmentSaveToFilesView.as_view(),
        name="chat-attachment-save-to-files",
    ),
    # Calls
    path(
        "api/v1/chat/call/diagnostic/signal",
        calls.CallDiagnosticSignalView.as_view(),
        name="chat-call-diagnostic-signal",
    ),
    path(
        f"{IN_CONVERSATION}/call",
        calls.CallStateView.as_view(),
        name="chat-call-state",
    ),
    path(
        f"{IN_CONVERSATION}/call/join",
        calls.CallJoinView.as_view(),
        name="chat-call-join",
    ),
    path(
        f"{IN_CONVERSATION}/call/leave",
        calls.CallLeaveView.as_view(),
        name="chat-call-leave",
    ),
    path(
        f"{IN_CONVERSATION}/call/signal",
        calls.CallSignalView.as_view(),
        name="chat-call-signal",
    ),
    path(
        f"{IN_CONVERSATION}/call/heartbeat",
        calls.CallHeartbeatView.as_view(),
        name="chat-call-heartbeat",
    ),
    # What an assistant does on its own
    path(
        f"{IN_CONVERSATION}/schedules",
        scheduled.ScheduledMessageListView.as_view(),
        name="chat-scheduled-messages",
    ),
    path(
        "api/v1/chat/schedules/<uuid:uuid>",
        scheduled.ScheduledMessageDetailView.as_view(),
        name="chat-scheduled-message-detail",
    ),
    path(
        f"{IN_CONVERSATION}/goals",
        goals.AgentGoalListView.as_view(),
        name="chat-agent-goals",
    ),
    path(
        "api/v1/chat/goals/<uuid:uuid>",
        goals.AgentGoalDetailView.as_view(),
        name="chat-agent-goal-detail",
    ),
]
