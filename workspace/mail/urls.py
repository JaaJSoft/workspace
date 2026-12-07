from django.urls import path

from .views import (
    accounts,
    attachments,
    compose,
    contacts,
    extractions,
    folders,
    labels,
    messages,
    rules,
    trusted_senders,
)

ACCOUNT = "api/v1/mail/accounts/<uuid:uuid>"
FOLDER = "api/v1/mail/folders/<uuid:uuid>"
MESSAGE = "api/v1/mail/messages/<uuid:uuid>"
ATTACHMENT = "api/v1/mail/attachments/<uuid:uuid>"
RULE = "api/v1/mail/rules/<uuid:uuid>"

urlpatterns = [
    # Accounts
    path(
        "api/v1/mail/autodiscover",
        accounts.MailAutodiscoverView.as_view(),
        name="mail-autodiscover",
    ),
    path(
        "api/v1/mail/oauth-providers",
        accounts.OAuthProviderListView.as_view(),
        name="mail-oauth-providers",
    ),
    path(
        "api/v1/mail/accounts",
        accounts.MailAccountListView.as_view(),
        name="mail-account-list",
    ),
    path(ACCOUNT, accounts.MailAccountDetailView.as_view(), name="mail-account-detail"),
    path(
        f"{ACCOUNT}/test",
        accounts.MailAccountTestView.as_view(),
        name="mail-account-test",
    ),
    path(
        f"{ACCOUNT}/sync",
        accounts.MailAccountSyncView.as_view(),
        name="mail-account-sync",
    ),
    # Folders and labels
    path(
        "api/v1/mail/folders",
        folders.MailFolderListView.as_view(),
        name="mail-folder-list",
    ),
    path(FOLDER, folders.MailFolderDetailView.as_view(), name="mail-folder-detail"),
    path(
        f"{FOLDER}/mark-read",
        folders.MailFolderMarkReadView.as_view(),
        name="mail-folder-mark-read",
    ),
    path(
        "api/v1/mail/labels",
        labels.MailLabelListView.as_view(),
        name="mail-label-list",
    ),
    path(
        "api/v1/mail/labels/<uuid:uuid>",
        labels.MailLabelDetailView.as_view(),
        name="mail-label-detail",
    ),
    # Messages
    path(
        "api/v1/mail/messages",
        messages.MailMessageListView.as_view(),
        name="mail-message-list",
    ),
    path(
        "api/v1/mail/messages/batch",
        messages.MailMessageBatchView.as_view(),
        name="mail-message-batch",
    ),
    path(
        "api/v1/mail/messages/send",
        compose.MailSendView.as_view(),
        name="mail-send",
    ),
    path(MESSAGE, messages.MailMessageDetailView.as_view(), name="mail-message-detail"),
    path(
        f"{MESSAGE}/body",
        messages.MailMessageBodyView.as_view(),
        name="mail-message-body",
    ),
    path(
        f"{MESSAGE}/headers",
        messages.MailMessageHeadersView.as_view(),
        name="mail-message-headers",
    ),
    path(
        f"{MESSAGE}/download",
        messages.MailMessageDownloadView.as_view(),
        name="mail-message-download",
    ),
    path(
        f"{MESSAGE}/compose",
        compose.MailComposePrefillView.as_view(),
        name="mail-message-compose",
    ),
    path(
        "api/v1/mail/messages/<uuid:message_uuid>/labels/<uuid:uuid>",
        labels.MailMessageLabelView.as_view(),
        name="mail-message-label",
    ),
    path(
        "api/v1/mail/drafts",
        compose.MailDraftListView.as_view(),
        name="mail-draft-list",
    ),
    path(
        "api/v1/mail/drafts/<uuid:uuid>",
        compose.MailDraftDetailView.as_view(),
        name="mail-draft-detail",
    ),
    path(
        "api/v1/mail/extractions/<uuid:uuid>",
        extractions.ExtractionDetailView.as_view(),
        name="mail-extraction-detail",
    ),
    path(
        ATTACHMENT,
        attachments.MailAttachmentDetailView.as_view(),
        name="mail-attachment-detail",
    ),
    path(
        f"{ATTACHMENT}/content",
        attachments.MailAttachmentContentView.as_view(),
        name="mail-attachment-content",
    ),
    path(
        f"{ATTACHMENT}/download",
        attachments.MailAttachmentDownloadView.as_view(),
        name="mail-attachment-download",
    ),
    path(
        f"{ATTACHMENT}/save-to-files",
        attachments.MailAttachmentSaveToFilesView.as_view(),
        name="mail-attachment-save-to-files",
    ),
    path(
        "api/v1/mail/recipients",
        contacts.RecipientListView.as_view(),
        name="mail-recipients",
    ),
    path(
        "api/v1/mail/correspondents",
        contacts.MailCorrespondentListView.as_view(),
        name="mail-correspondents",
    ),
    path(
        "api/v1/mail/trusted-senders",
        trusted_senders.MailTrustedSenderListView.as_view(),
        name="mail-trusted-senders",
    ),
    path(
        "api/v1/mail/trusted-senders/<str:email>",
        trusted_senders.MailTrustedSenderView.as_view(),
        name="mail-trusted-sender",
    ),
    # Rules
    path(
        "api/v1/mail/rules",
        rules.MailRuleListView.as_view(),
        name="mail-rule-list",
    ),
    path(
        "api/v1/mail/rules/reorder",
        rules.MailRuleReorderView.as_view(),
        name="mail-rule-reorder",
    ),
    path(
        "api/v1/mail/rules/test",
        rules.MailRuleTestView.as_view(),
        name="mail-rule-test",
    ),
    path(RULE, rules.MailRuleDetailView.as_view(), name="mail-rule-detail"),
    path(
        f"{RULE}/apply",
        rules.MailRuleApplyView.as_view(),
        name="mail-rule-apply",
    ),
    path(
        "api/v1/mail/rules/<uuid:rule_uuid>/logs",
        rules.MailRuleLogListView.as_view(),
        name="mail-rule-logs",
    ),
]
