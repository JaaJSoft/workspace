import json

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.db import models
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from workspace.common.uuids import uuid_v7_or_v4

from .services.addresses import derive_recipients_text
from .services.attachment_names import attachment_blob_name


class MailAccount(models.Model):
    """IMAP/SMTP mail account linked to a user."""

    class AuthMethod(models.TextChoices):
        PASSWORD = "password", "Password"
        OAUTH2 = "oauth2", "OAuth2"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mail_accounts",
    )
    email = models.EmailField()
    display_name = models.CharField(max_length=255, blank=True, default="")
    signature = models.TextField(blank=True, default="")
    auth_method = models.CharField(
        max_length=10,
        choices=AuthMethod.choices,
        default=AuthMethod.PASSWORD,
    )

    # IMAP settings
    imap_host = models.CharField(max_length=255)
    imap_port = models.PositiveIntegerField(default=993)
    imap_use_ssl = models.BooleanField(default=True)

    # SMTP settings
    smtp_host = models.CharField(max_length=255)
    smtp_port = models.PositiveIntegerField(default=587)
    smtp_use_tls = models.BooleanField(default=True)

    # Credentials
    username = models.CharField(max_length=255)
    password_encrypted = models.BinaryField(null=True, blank=True)

    # OAuth2 sign-in: Google, Microsoft or the generic provider
    oauth2_provider = models.CharField(max_length=50, blank=True, default="")
    oauth2_data_encrypted = models.BinaryField(null=True, blank=True)

    # IMAP folder hierarchy
    imap_delimiter = models.CharField(max_length=5, default="/")
    # The server lists an all-mail mailbox (``\All``, Gmail's All Mail), which
    # the sync skips: there, a message taken out of the Inbox is archived.
    archives_in_all_mail = models.BooleanField(default=False, editable=False)

    # Sync state
    is_active = models.BooleanField(default=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_sync_error = models.TextField(blank=True, default="")
    # The last connection test: when it ran, and what each server answered,
    # null for one that let the account in.
    last_checked_at = models.DateTimeField(null=True, blank=True)
    imap_error = models.CharField(max_length=500, null=True, blank=True)
    smtp_error = models.CharField(max_length=500, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["email"]
        indexes = [
            # Serves the sync dispatcher, which selects active accounts whose
            # last_sync_at is past the due threshold. Without it the periodic
            # scan reads every account row on every tick.
            models.Index(
                fields=["is_active", "last_sync_at"], name="mail_active_synced"
            ),
        ]

    def __str__(self):
        return self.email

    def set_password(self, plaintext):
        from workspace.common.encryption import encrypt

        self.password_encrypted = encrypt(plaintext)

    def get_password(self):
        from workspace.common.encryption import decrypt

        if not self.password_encrypted:
            return ""
        return decrypt(bytes(self.password_encrypted))

    def set_oauth2_data(self, data):
        from workspace.common.encryption import encrypt

        self.oauth2_data_encrypted = encrypt(json.dumps(data))

    def get_oauth2_data(self):
        from workspace.common.encryption import decrypt

        if not self.oauth2_data_encrypted:
            return None
        return json.loads(decrypt(bytes(self.oauth2_data_encrypted)))


class MailFolder(models.Model):
    """IMAP folder synced from a mail account."""

    class FolderType(models.TextChoices):
        INBOX = "inbox", _("Inbox")
        SENT = "sent", _("Sent")
        DRAFTS = "drafts", _("Drafts")
        TRASH = "trash", _("Trash")
        SPAM = "spam", _("Spam")
        ARCHIVE = "archive", _("Archive")
        OTHER = "other", pgettext_lazy("mail folder type", "Other")

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    account = models.ForeignKey(
        MailAccount,
        on_delete=models.CASCADE,
        related_name="folders",
    )
    name = models.CharField(max_length=255)
    display_name = models.CharField(max_length=255)
    folder_type = models.CharField(
        max_length=10,
        choices=FolderType.choices,
        default=FolderType.OTHER,
    )

    icon = models.CharField(max_length=50, null=True, blank=True)
    color = models.CharField(max_length=30, null=True, blank=True)
    is_hidden = models.BooleanField(default=False)
    # When True, the AI auto-classification (labels) task is not dispatched for
    # this folder during sync. Purely local - no IMAP side effect. Does NOT
    # affect AI event extraction or user-defined rules.
    ai_classify_disabled = models.BooleanField(default=False)
    # The last UID of a first sync whose messages wait for the nightly AI
    # backfill (mail/services/ai_backfill.py). None when nothing waits.
    ai_backfill_uid = models.BigIntegerField(null=True, blank=True)

    # Merged duplicates: this folder is a synonym of `alias_of`, and the app
    # reads, counts and files under that one instead. Purely local - the
    # mailbox keeps syncing on its own UIDs. Groups are exactly two levels
    # deep, which is what lets folder_group_ids() be a single query.
    alias_of = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="aliases",
    )

    uid_validity = models.BigIntegerField(default=0)
    message_count = models.IntegerField(default=0)
    unread_count = models.IntegerField(default=0)
    last_sync_uid = models.BigIntegerField(default=0)
    # The messages at or below last_sync_uid that could not be stored, which
    # the next passes fetch again: {"<uid>": <failed attempts>}. Written
    # together with last_sync_uid, since each is only right with the other.
    failed_uids = models.JSONField(default=dict, blank=True, editable=False)
    # When the first sync pass ended without error: an empty folder keeps its
    # cursor at 0, and the mail it gets next is new, not a first import.
    # None again after a UIDVALIDITY reset.
    first_synced_at = models.DateTimeField(null=True, blank=True, editable=False)
    # What the server said of the mailbox when the last complete sync pass
    # selected it (imap_sync.remote_state); None when it cannot be trusted.
    remote_state = models.JSONField(null=True, blank=True, editable=False)
    # Counts the times remote_state was declared untrustworthy. A sync pass
    # stores the state it read only if nobody did so while it ran.
    remote_state_version = models.PositiveIntegerField(default=0, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["account", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "name"],
                name="unique_mail_folder",
            ),
            models.CheckConstraint(
                condition=~models.Q(alias_of=models.F("uuid")),
                name="mail_folder_alias_not_self",
            ),
        ]
        indexes = [
            models.Index(fields=["account", "folder_type"]),
        ]

    def __str__(self):
        return f"{self.account.email} / {self.display_name}"

    @property
    def receives_new_mail(self):
        """Whether a message that appears here is mail arriving for the user.

        Sent and Drafts hold what the user wrote; Spam holds what the server
        rejected and Trash what someone threw away, where a move by another
        client also shows up under a new UID. None of it is news, nor input
        for the classifier or the calendar.
        """
        return self.folder_type not in _NOT_RECEIVING_FOLDER_TYPES


_NOT_RECEIVING_FOLDER_TYPES = frozenset(
    {
        MailFolder.FolderType.SENT,
        MailFolder.FolderType.DRAFTS,
        MailFolder.FolderType.TRASH,
        MailFolder.FolderType.SPAM,
    }
)


class MailLabel(models.Model):
    """User-defined label that can be applied to mail messages.

    A label belongs to the person, not to one of their accounts: it lives in
    this workspace only, so it can hold messages of every account they have.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mail_labels",
    )
    name = models.CharField(max_length=100)
    # What belongs in this label, in the owner's words. Fed to the AI
    # classifier, so the cap keeps the per-batch label block cheap.
    description = models.CharField(max_length=200, blank=True, default="")
    color = models.CharField(max_length=30, blank=True, default="")
    icon = models.CharField(max_length=50, blank=True, default="")
    position = models.PositiveIntegerField(default=0)
    unread_count = models.IntegerField(default=0)
    # True: the AI classifier applying this label pushes a notification (labels mode only).
    notify_on_apply = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                "owner",
                Lower("name"),
                name="unique_mail_label_per_owner",
            ),
        ]

    def __str__(self):
        return self.name


class MailMessage(models.Model):
    """Email message synced from IMAP."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    account = models.ForeignKey(
        MailAccount,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    folder = models.ForeignKey(
        MailFolder,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    message_id = models.CharField(max_length=512, blank=True, default="")
    in_reply_to = models.CharField(max_length=512, blank=True, default="")
    # Space-separated Message-ID chain of the thread, oldest first. Unbounded
    # by nature (one id per hop), hence TextField rather than CharField.
    references = models.TextField(blank=True, default="")
    imap_uid = models.BigIntegerField()
    subject = models.CharField(max_length=1000, blank=True, default="")

    from_email = models.CharField(max_length=254, blank=True, default="")
    from_name = models.CharField(max_length=255, blank=True, default="")
    to_addresses = models.JSONField(default=list)
    cc_addresses = models.JSONField(default=list)
    bcc_addresses = models.JSONField(default=list)
    # Where answers go instead of the sender, same shape as to/cc: a list,
    # a contact form or a ticketing system names it.
    reply_to_addresses = models.JSONField(default=list)

    # Search-only flattening of to/cc, recomputed in save(); never write
    # it by hand. The JSON lists above stay the source of truth.
    recipients_text = models.TextField(blank=True, default="")

    date = models.DateTimeField(null=True, blank=True)
    snippet = models.CharField(max_length=300, blank=True, default="")
    body_text = models.TextField(blank=True, default="")
    body_html = models.TextField(blank=True, default="")

    is_read = models.BooleanField(default=False)
    is_starred = models.BooleanField(default=False)
    is_answered = models.BooleanField(default=False)
    is_draft = models.BooleanField(default=False)
    has_attachments = models.BooleanField(default=False)
    has_calendar_event = models.BooleanField(default=False)
    ai_summary = models.TextField(blank=True, default="")

    deleted_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["folder", "imap_uid"],
                name="unique_mail_message_uid",
            ),
        ]
        indexes = [
            models.Index(fields=["folder", "deleted_at", "-date"]),
            models.Index(fields=["account", "deleted_at", "-date"]),
            models.Index(fields=["account", "is_starred", "-date"]),
            models.Index(fields=["account", "message_id"]),
            # (folder, imap_uid) already covered by UniqueConstraint above.
            models.Index(
                fields=["account", "is_read", "deleted_at"], name="mail_acct_read_del"
            ),
        ]

    def __str__(self):
        return self.subject or "(no subject)"

    def save(self, *args, **kwargs):
        self.recipients_text = derive_recipients_text(
            self.to_addresses, self.cc_addresses
        )
        super().save(*args, **kwargs)


class MailMessageLabel(models.Model):
    """Junction table linking mail messages to labels."""

    message = models.ForeignKey(
        MailMessage,
        on_delete=models.CASCADE,
        related_name="message_labels",
    )
    label = models.ForeignKey(
        MailLabel,
        on_delete=models.CASCADE,
        related_name="label_links",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "label"],
                name="unique_mail_message_label",
            ),
        ]

    def __str__(self):
        return f"{self.message} / {self.label.name}"


def mail_attachment_path(instance, filename):
    account = instance.message.account
    return attachment_blob_name(
        f"mail/attachments/{account.owner_id}/{account.pk}",
        filename,
        max_length=instance._meta.get_field("content").max_length,
    )


class MailAttachment(models.Model):
    """Attachment linked to a mail message."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    message = models.ForeignKey(
        MailMessage,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=255, default="application/octet-stream")
    size = models.BigIntegerField(default=0)
    content = models.FileField(upload_to=mail_attachment_path)
    content_id = models.CharField(max_length=255, blank=True, default="")
    is_inline = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["filename"]

    def __str__(self):
        return self.filename


class MailDraft(models.Model):
    """A message being written, whose copy in the Drafts folder each save
    replaces.

    A server cannot edit a message: every save appends a new copy, and the
    copies before it go. All of them carry `message_id`, which is how a save
    finds the ones an earlier save left, even when that save failed half way.
    `content` is the newest version, on the server once `saved_revision`
    reaches `revision`.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class Failure(models.TextChoices):
        NO_DRAFTS_FOLDER = "no_drafts_folder", _("The account has no Drafts folder.")
        ATTACHMENT_GONE = "attachment_gone", _("An attachment is no longer available.")
        REFUSED = "refused", _("The mail server refused the draft.")
        UNREACHABLE = "unreachable", _("The mail server could not be reached.")
        INCOMPLETE = (
            "incomplete",
            _(
                "The draft reached the mail server, but the copies it replaces may remain."
            ),
        )

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    account = models.ForeignKey(
        MailAccount, on_delete=models.CASCADE, related_name="drafts"
    )
    message_id = models.CharField(max_length=512)
    # The copy in Drafts the last save left, or the stored draft this one
    # took over until its first save lands.
    copy = models.ForeignKey(
        MailMessage,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    # A draft of another account this one moved from: discarded once this
    # one's first save lands, so the content is never on neither server.
    supersedes = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    content = models.JSONField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=0)
    saved_revision = models.PositiveIntegerField(default=0)
    discarded = models.BooleanField(default=False)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.COMPLETED
    )
    failure = models.CharField(
        max_length=32, choices=Failure.choices, blank=True, default=""
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            # Two drafts going on with one stored copy would each keep their
            # own copy of it.
            models.UniqueConstraint(
                fields=["copy"],
                condition=models.Q(discarded=False),
                name="unique_live_draft_copy",
            ),
        ]

    def __str__(self):
        return self.message_id


class MailExtraction(models.Model):
    """One row per item extracted from a mail by an LLM (or future
    rule-based extractor). Polymorphic: `target` is a GenericForeignKey
    to whatever was extracted - today only calendar.Event, tomorrow
    possibly package trackings, invoices, etc.

    A single MailMessage can have N extractions (one mail mentioning
    two RDV produces two rows). When a target is deleted from elsewhere
    (e.g., user removes the event from the calendar UI), the
    GenericForeignKey lookup returns None on subsequent access while
    target_object_id keeps the dangling UUID, so the extraction row
    stays in place as an audit record. Callers (serializer, dismiss
    endpoint) already guard on `target is not None` to handle this.
    """

    class Kind(models.TextChoices):
        EVENT = "event", "Event"

    class Status(models.TextChoices):
        DETECTED = "detected", "Detected"
        DISMISSED = "dismissed", "Dismissed"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    mail_message = models.ForeignKey(
        MailMessage,
        on_delete=models.CASCADE,
        related_name="extractions",
    )
    kind = models.CharField(max_length=32, choices=Kind.choices)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DETECTED,
    )

    target_content_type = models.ForeignKey(
        "contenttypes.ContentType",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    target_object_id = models.UUIDField(null=True, blank=True)
    target = GenericForeignKey("target_content_type", "target_object_id")

    confidence = models.CharField(max_length=8, blank=True, default="")
    model_used = models.CharField(max_length=64, blank=True, default="")
    raw_output = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["mail_message", "kind"]),
            models.Index(fields=["target_content_type", "target_object_id"]),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.kind} extraction from {self.mail_message_id}"


class MailRule(models.Model):
    """User-defined rule that applies actions to incoming mail messages."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    account = models.ForeignKey(
        MailAccount,
        on_delete=models.CASCADE,
        related_name="rules",
    )
    name = models.CharField(max_length=120)
    is_enabled = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)
    stop_processing = models.BooleanField(default=False)

    conditions = models.JSONField(default=dict)
    actions = models.JSONField(default=list)

    last_matched_at = models.DateTimeField(null=True, blank=True)
    match_count = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["account", "position", "created_at"]
        indexes = [
            models.Index(fields=["account", "is_enabled", "position"]),
        ]

    def __str__(self):
        return f"{self.account.email} / {self.name}"


class MailRuleLog(models.Model):
    """Audit trail: which rule fired on which message and what changed."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    rule = models.ForeignKey(
        MailRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="logs",
    )
    rule_name_snapshot = models.CharField(max_length=120, blank=True, default="")
    message = models.ForeignKey(
        MailMessage,
        on_delete=models.CASCADE,
        related_name="rule_logs",
    )
    actions_applied = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["message", "-created_at"]),
            models.Index(fields=["rule", "-created_at"]),
        ]

    def __str__(self):
        return f"log {self.uuid} (rule={self.rule_name_snapshot or 'deleted'})"


class MailTrustedSender(models.Model):
    """A sender whose messages load their remote images without asking.

    Remote images are blocked by default because loading one tells the sender
    when, and from which address, the message was read.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mail_trusted_senders",
    )
    # Stored lowercased: the same sender writes its address in any case.
    email = models.CharField(max_length=254)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "email"], name="mail_trusted_sender_unique"
            ),
        ]

    def __str__(self):
        return f"{self.owner_id} trusts {self.email}"


class MailCorrespondent(models.Model):
    """An address an account exchanged messages with, and how many.

    Recounted from the stored messages by ``services/correspondents.py``,
    never written anywhere else.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    account = models.ForeignKey(
        MailAccount,
        on_delete=models.CASCADE,
        related_name="correspondents",
    )
    # Stored lowercased: the same person writes their address in any case.
    email = models.CharField(max_length=254)
    # The name the address shows up with most often.
    name = models.CharField(max_length=255, blank=True, default="")
    message_count = models.PositiveIntegerField(default=0)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-message_count", "email", "uuid"]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "email"], name="mail_correspondent_unique"
            ),
        ]

    def __str__(self):
        return f"{self.email} ({self.message_count})"
