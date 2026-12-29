from datetime import UTC

import mistune
from django.db.models import QuerySet
from django.urls import reverse
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import (
    ApiModelSerializer,
    InstantField,
    SummaryField,
    unreachable,
)
from workspace.common.url_guard import UnsafeUrl, check_remote_host
from workspace.users.serializers import UserSummarySerializer

from .models import (
    MailAccount,
    MailAttachment,
    MailCorrespondent,
    MailDraft,
    MailExtraction,
    MailFolder,
    MailLabel,
    MailMessage,
    MailRule,
    MailRuleLog,
    MailTrustedSender,
)
from .queries import user_accounts, user_folders, user_labels
from .services.folder_tree import folder_parents
from .services.network_policy import mail_network_policy
from .services.rules.schema import (
    SchemaError,
    costly_pattern,
    has_blank_value,
    parse_actions,
    parse_conditions,
    unreadable_pattern,
    validate_tree_limits,
)

# escape=True so raw HTML in the AI summary is escaped instead of executed when
# the rendered string is injected via Alpine x-html. mistune.html() uses escape=False.
_md = mistune.create_markdown(
    escape=True,
    plugins=["strikethrough", "footnotes", "table", "speedup"],
)

COMPOSE_MODES = ("reply", "reply_all", "forward", "draft")


def _own_accounts(queryset, context):
    return queryset.filter(pk__in=user_accounts(context["request"].user))


def _own_folders(queryset, context):
    return queryset.filter(pk__in=user_folders(context["request"].user))


def _own_labels(queryset, context):
    return queryset.filter(pk__in=user_labels(context["request"].user))


class _ReadOnlyOnceSet:
    """A relation named when the row is created and never moved after: an
    update that names it is refused under its field."""

    fixed_fields = ()

    def validate(self, attrs):
        if self.instance is not None:
            for name in self.fixed_fields:
                if name in attrs and attrs[name] != getattr(self.instance, name):
                    raise serializers.ValidationError(
                        {name: [_("This cannot be changed once set.")]}
                    )
        return super().validate(attrs)


# --- small objects -------------------------------------------------------------


class MailAccountSummarySerializer(ApiModelSerializer):
    class Meta:
        model = MailAccount
        fields = ["uuid", "email", "display_name"]


class MailFolderSummarySerializer(ApiModelSerializer):
    type = serializers.ChoiceField(
        source="folder_type", choices=MailFolder.FolderType.choices
    )

    class Meta:
        model = MailFolder
        fields = ["uuid", "name", "display_name", "type"]


class MailMessageSummarySerializer(ApiModelSerializer):
    class Meta:
        model = MailMessage
        fields = ["uuid", "subject"]


class MailLabelSummarySerializer(ApiModelSerializer):
    class Meta:
        model = MailLabel
        fields = ["uuid", "name", "color"]


# --- accounts --------------------------------------------------------------------


class MailAccountSerializer(ApiModelSerializer):
    has_imap_ssl = serializers.BooleanField(source="imap_use_ssl", required=False)
    has_smtp_starttls = serializers.BooleanField(source="smtp_use_tls", required=False)
    has_all_mail_archive = serializers.BooleanField(
        source="archives_in_all_mail",
        read_only=True,
        help_text=(
            "Whether the server keeps every message in an all-mail mailbox, "
            "where archiving is taking a message out of the Inbox."
        ),
    )
    password = serializers.CharField(write_only=True)
    imap_error = serializers.CharField(
        read_only=True,
        allow_null=True,
        help_text="What the IMAP server answered to the last test; null when it let the account in.",
    )
    smtp_error = serializers.CharField(read_only=True, allow_null=True)

    class Meta:
        model = MailAccount
        fields = [
            "uuid",
            "email",
            "display_name",
            "signature",
            "auth_method",
            "imap_host",
            "imap_port",
            "has_imap_ssl",
            "smtp_host",
            "smtp_port",
            "has_smtp_starttls",
            "username",
            "password",
            "is_active",
            "has_all_mail_archive",
            "last_sync_at",
            "last_sync_error",
            "last_checked_at",
            "imap_error",
            "smtp_error",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "uuid",
            "auth_method",
            "last_sync_at",
            "last_sync_error",
            "last_checked_at",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            "signature": {"max_length": 5000},
            "imap_port": {"min_value": 1, "max_value": 65535},
            "smtp_port": {"min_value": 1, "max_value": 65535},
        }

    def _allowed(self, host):
        # A name passes here and is resolved and checked again each time a
        # connection is opened.
        try:
            check_remote_host(host, mail_network_policy())
        except UnsafeUrl as exc:
            raise serializers.ValidationError(exc.user_message) from None
        return host

    def validate_imap_host(self, value):
        return self._allowed(value)

    def validate_smtp_host(self, value):
        return self._allowed(value)

    def validate_email(self, value):
        if self.instance is not None and value != self.instance.email:
            raise serializers.ValidationError(_("This cannot be changed once set."))
        return value


class AutodiscoverRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class MailServersSerializer(serializers.Serializer):
    """What a domain publishes about its mail servers, under the names an
    account takes them: every one null when it publishes nothing."""

    imap_host = serializers.CharField(allow_null=True)
    imap_port = serializers.IntegerField(allow_null=True)
    has_imap_ssl = serializers.BooleanField(allow_null=True)
    smtp_host = serializers.CharField(allow_null=True)
    smtp_port = serializers.IntegerField(allow_null=True)
    has_smtp_starttls = serializers.BooleanField(allow_null=True)


class OAuthProviderSerializer(serializers.Serializer):
    slug = serializers.CharField(source="provider")
    name = serializers.CharField()


# --- labels ----------------------------------------------------------------------


class MailLabelSerializer(ApiModelSerializer):
    is_notifying = serializers.BooleanField(
        source="notify_on_apply",
        required=False,
        help_text="Whether putting the label on a message notifies its owner.",
    )

    class Meta:
        model = MailLabel
        fields = [
            "uuid",
            "name",
            "description",
            "color",
            "icon",
            "position",
            "is_notifying",
            "unread_count",
        ]
        read_only_fields = ["uuid", "unread_count"]
        # The model's own check would name the owner, whom the client never sends.
        validators = []

    def validate_name(self, name):
        # The same name as `label_name=` matches it: ignoring case and accents.
        taken = user_labels(self.context["request"].user).filter(name__fiexact=name)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(
                _("You already have a label with this name.")
            )
        return name


# --- folders ---------------------------------------------------------------------


class MailFolderSerializer(_ReadOnlyOnceSet, ApiModelSerializer):
    account = SummaryField(
        MailAccountSummarySerializer,
        queryset=MailAccount.objects.all(),
        narrow=_own_accounts,
    )
    name = serializers.CharField(
        read_only=True, help_text="The whole path of the mailbox on its server."
    )
    display_name = serializers.CharField(
        max_length=255, help_text="The last part of the path: writing it renames."
    )
    type = serializers.ChoiceField(
        source="folder_type", choices=MailFolder.FolderType.choices, read_only=True
    )
    parent = SummaryField(
        MailFolderSummarySerializer,
        queryset=MailFolder.objects.all(),
        narrow=_own_folders,
        required=False,
        allow_null=True,
        help_text="The folder it sits in; null at the root. Writing it moves the folder.",
    )
    alias_of = SummaryField(
        MailFolderSummarySerializer,
        queryset=MailFolder.objects.all(),
        narrow=_own_folders,
        required=False,
        allow_null=True,
        help_text=(
            "The folder this one is merged into, which then shows the messages "
            "of both; null detaches it. Not for a folder being created."
        ),
    )
    aliases = MailFolderSummarySerializer(many=True, read_only=True)
    is_ai_classified = serializers.BooleanField(
        required=False,
        help_text="Whether the assistant labels the messages arriving here.",
    )
    # Counters are stored per physical folder; the API speaks in logical
    # folders, so the group total is summed here rather than denormalized
    # onto the canonical row. Callers must prefetch_related("aliases").
    message_count = serializers.SerializerMethodField()
    unread_count = serializers.SerializerMethodField()
    fixed_fields = ("account",)

    class Meta:
        model = MailFolder
        fields = [
            "uuid",
            "account",
            "name",
            "display_name",
            "parent",
            "type",
            "icon",
            "color",
            "is_hidden",
            "is_ai_classified",
            "alias_of",
            "aliases",
            "message_count",
            "unread_count",
        ]
        read_only_fields = ["uuid"]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is None and attrs.get("alias_of") is not None:
            raise serializers.ValidationError(
                {"alias_of": [_("A folder is merged once it has been created.")]}
            )
        return attrs

    def _parents(self):
        root = self.root
        if not hasattr(root, "_folder_parents"):
            rows = root.instance
            if not isinstance(rows, list | tuple | QuerySet):
                rows = [rows]
            root._folder_parents = folder_parents(list(rows))
        return root._folder_parents

    def to_representation(self, folder):
        folder.parent = self._parents().get(folder.pk)
        folder.is_ai_classified = not folder.ai_classify_disabled
        return super().to_representation(folder)

    def get_message_count(self, folder) -> int:
        return folder.message_count + sum(a.message_count for a in folder.aliases.all())

    def get_unread_count(self, folder) -> int:
        return folder.unread_count + sum(a.unread_count for a in folder.aliases.all())


# --- messages --------------------------------------------------------------------


class AddressSerializer(serializers.Serializer):
    name = serializers.CharField(allow_blank=True)
    email = serializers.CharField(allow_blank=True)


@extend_schema_field(AddressSerializer(many=True))
class AddressesField(serializers.JSONField):
    """The addresses of a header, as the message was parsed."""

    def __init__(self, **kwargs):
        super().__init__(read_only=True, **kwargs)


class MailAttachmentSerializer(ApiModelSerializer):
    content_url = serializers.SerializerMethodField()
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = MailAttachment
        fields = [
            "uuid",
            "filename",
            "content_type",
            "size",
            "content_id",
            "is_inline",
            "content_url",
            "download_url",
        ]

    def get_content_url(self, attachment) -> str:
        return reverse("mail-attachment-content", args=[attachment.uuid])

    def get_download_url(self, attachment) -> str:
        return reverse("mail-attachment-download", args=[attachment.uuid])


class _ExtractionTargetEventSerializer(serializers.Serializer):
    """Minimal embed of a calendar.Event inside a MailExtraction payload.
    Defined here to avoid a circular import from calendar.serializers."""

    uuid = serializers.UUIDField(read_only=True)
    title = serializers.CharField(read_only=True)
    start = serializers.DateTimeField(read_only=True)
    end = serializers.DateTimeField(read_only=True, allow_null=True)
    is_all_day = serializers.BooleanField(source="all_day", read_only=True)
    location = serializers.CharField(read_only=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.all_day:
            # Same contract as calendar's EventSerializer: an all-day value
            # is a UTC-midnight day label, sent date-only so no reader's
            # zone can move it to the previous day.
            data["start"] = instance.start.astimezone(UTC).date().isoformat()
            if instance.end:
                data["end"] = instance.end.astimezone(UTC).date().isoformat()
        return data


class MailExtractionSerializer(ApiModelSerializer):
    target = serializers.SerializerMethodField()

    class Meta:
        model = MailExtraction
        fields = ["uuid", "kind", "target"]

    @extend_schema_field(_ExtractionTargetEventSerializer(allow_null=True))
    def get_target(self, extraction):
        target = extraction.target
        if target is None:
            return None
        if extraction.kind == MailExtraction.Kind.EVENT:
            return _ExtractionTargetEventSerializer(target).data
        return None


class MailMessageSerializer(ApiModelSerializer):
    """A message as every route answers it: what it says about itself, never
    its body, which is read at ``/body``."""

    account = SummaryField(MailAccountSummarySerializer, read_only=True)
    folder = SummaryField(
        MailFolderSummarySerializer,
        queryset=MailFolder.objects.all(),
        narrow=_own_folders,
        required=False,
        help_text="Writing it moves the message, into a folder of its account.",
    )
    from_address = serializers.SerializerMethodField()
    to_addresses = AddressesField()
    cc_addresses = AddressesField()
    bcc_addresses = AddressesField()
    reply_to_addresses = AddressesField()
    is_sender_trusted = serializers.SerializerMethodField(
        help_text="Whether the remote images of this sender load without asking."
    )
    ai_summary_html = serializers.SerializerMethodField()
    labels = serializers.SerializerMethodField()
    attachments = MailAttachmentSerializer(many=True, read_only=True)
    extractions = serializers.SerializerMethodField()

    class Meta:
        model = MailMessage
        fields = [
            "uuid",
            "account",
            "folder",
            "message_id",
            "subject",
            "from_address",
            "to_addresses",
            "cc_addresses",
            "bcc_addresses",
            "reply_to_addresses",
            "date",
            "snippet",
            "is_read",
            "is_starred",
            "is_answered",
            "is_draft",
            "has_attachments",
            "has_calendar_event",
            "is_sender_trusted",
            "ai_summary",
            "ai_summary_html",
            "labels",
            "attachments",
            "extractions",
            "created_at",
        ]
        read_only_fields = [
            "uuid",
            "message_id",
            "subject",
            "date",
            "snippet",
            "is_answered",
            "is_draft",
            "has_attachments",
            "has_calendar_event",
            "created_at",
        ]
        extra_kwargs = {
            "is_read": {"required": False},
            "is_starred": {"required": False},
            "ai_summary": {"required": False},
        }

    @extend_schema_field(AddressSerializer)
    def get_from_address(self, message):
        return {"name": message.from_name, "email": message.from_email}

    def _trusted(self, owner_id):
        """The senders *owner_id* trusts, read once for the rows of an answer."""
        cache = self.root.__dict__.setdefault("_trusted_senders", {})
        if owner_id not in cache:
            cache[owner_id] = set(
                MailTrustedSender.objects.filter(owner_id=owner_id).values_list(
                    "email", flat=True
                )
            )
        return cache[owner_id]

    def get_is_sender_trusted(self, message) -> bool:
        email = (message.from_email or "").strip().lower()
        return bool(email) and email in self._trusted(message.account.owner_id)

    def get_ai_summary_html(self, message) -> str | None:
        return _md(message.ai_summary) if message.ai_summary else None

    @extend_schema_field(MailLabelSummarySerializer(many=True))
    def get_labels(self, message):
        # Served from the prefetch, in the order of the labels.
        return MailLabelSummarySerializer(
            [link.label for link in message.message_labels.all()], many=True
        ).data

    @extend_schema_field(MailExtractionSerializer(many=True))
    def get_extractions(self, message):
        return MailExtractionSerializer(message.detected_extractions, many=True).data


class MessageBodySerializer(serializers.Serializer):
    """The body of a message, cleaned for display on the way out."""

    text = serializers.CharField(allow_blank=True)
    html = serializers.CharField(
        allow_blank=True,
        help_text="Its `cid:` pictures point at the attachments that hold them.",
    )
    has_remote_images = serializers.BooleanField()
    embedded_attachments = serializers.ListField(
        child=serializers.UUIDField(),
        help_text="The attachments the body shows as pictures.",
    )


class MessageHeadersSerializer(serializers.Serializer):
    headers = serializers.CharField(help_text="As the server stores them.")


class MessageBatchEditSerializer(serializers.Serializer):
    is_read = serializers.BooleanField(required=False)
    is_starred = serializers.BooleanField(required=False)
    folder = SummaryField(
        MailFolderSummarySerializer,
        queryset=MailFolder.objects.all(),
        narrow=_own_folders,
        required=False,
        help_text="The messages of its account move there; the others are left.",
    )

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError(
                _("Name is_read, is_starred or folder to change.")
            )
        return attrs


class MessageDeleteSerializer(serializers.Serializer):
    trash_only = serializers.BooleanField(
        default=False,
        help_text=(
            "Never delete for good: a message already in the Trash stays there, "
            "and one of an account without a Trash folder is not deleted."
        ),
    )


class MessageBatchDeleteSerializer(MessageDeleteSerializer):
    """The `data` of a batch delete, which may go without."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("required", False)
        super().__init__(*args, **kwargs)


class MessageBatchLabelSerializer(serializers.Serializer):
    label = SummaryField(
        MailLabelSummarySerializer, queryset=MailLabel.objects.all(), narrow=_own_labels
    )


class ComposeQuerySerializer(serializers.Serializer):
    mode = serializers.ChoiceField(choices=COMPOSE_MODES)


class _ComposeAttachmentSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    filename = serializers.CharField()
    size = serializers.IntegerField()


class ComposePrefillSerializer(serializers.Serializer):
    """A `services.compose.Prefill`, as the compose dialog opens it."""

    account = MailAccountSummarySerializer()
    to = serializers.ListField(child=serializers.CharField())
    cc = serializers.ListField(child=serializers.CharField())
    bcc = serializers.ListField(child=serializers.CharField())
    subject = serializers.CharField()
    body_text = serializers.CharField(trim_whitespace=False)
    signature_block = serializers.CharField(trim_whitespace=False)
    in_reply_to = serializers.UUIDField(source="reply_message_id", allow_null=True)
    attachments = _ComposeAttachmentSerializer(many=True)
    replaces = serializers.UUIDField(
        source="draft_id",
        allow_null=True,
        help_text="The draft being resumed: saving again replaces it.",
    )


class OutgoingMessageSerializer(serializers.Serializer):
    """What a message being written holds, sent or kept as a draft."""

    account = SummaryField(
        MailAccountSummarySerializer,
        queryset=MailAccount.objects.all(),
        narrow=_own_accounts,
    )
    to = serializers.ListField(
        child=serializers.EmailField(), required=False, default=list
    )
    cc = serializers.ListField(
        child=serializers.EmailField(), required=False, default=list
    )
    bcc = serializers.ListField(
        child=serializers.EmailField(), required=False, default=list
    )
    subject = serializers.CharField(
        max_length=1000, required=False, default="", allow_blank=True
    )
    body_html = serializers.CharField(required=False, default="", allow_blank=True)
    body_text = serializers.CharField(required=False, default="", allow_blank=True)
    reply_to = serializers.CharField(
        max_length=255,
        required=False,
        default="",
        allow_blank=True,
        help_text="The address answers should go to: the Reply-To header.",
    )
    in_reply_to = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text=(
            "The message being answered. The threading headers are derived "
            "from it; one that cannot be found is left out."
        ),
    )
    attachments = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        help_text="Attachments of the caller's stored messages, as a forward carries.",
    )


class SendEmailSerializer(OutgoingMessageSerializer):
    to = serializers.ListField(child=serializers.EmailField(), min_length=1)
    files = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        help_text="Files of the caller's to attach, by uuid.",
    )
    file = serializers.ListField(
        child=serializers.FileField(),
        required=False,
        write_only=True,
        help_text="Files uploaded with the request, the field repeated.",
    )


class DraftSaveSerializer(OutgoingMessageSerializer):
    replaces = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text=(
            "A stored draft of the Drafts folder this one goes on with: its "
            "copy is replaced by the first save. Sent alone, it only starts "
            "the draft that does, with nothing saved."
        ),
    )
    supersedes = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text=(
            "A draft of another account this one moves from: deleted once "
            "this one is in its Drafts folder. One that cannot be found is "
            "left alone."
        ),
    )


class DraftTakeOverSerializer(serializers.Serializer):
    replaces = serializers.UUIDField()

    def validate_replaces(self, value):
        """The stored draft as a row of the caller's Drafts folders. One out
        of reach is refused in the words a nonexistent one gets."""
        from .services.drafts import stored_draft

        message = (
            MailMessage.objects.filter(
                uuid=value,
                account__in=user_accounts(self.context["request"].user),
            )
            .select_related("account")
            .first()
        )
        message = message and stored_draft(message.account, message.uuid)
        if message is None:
            raise unreachable()
        return message


class DraftUpdateSerializer(OutgoingMessageSerializer):
    """A draft saved again. Its account is the one it was started on."""

    account = SummaryField(
        MailAccountSummarySerializer,
        queryset=MailAccount.objects.all(),
        narrow=_own_accounts,
        required=False,
    )

    def validate_account(self, value):
        if value != self.context["draft"].account:
            raise serializers.ValidationError(
                _("A draft stays on the account it was started on.")
            )
        return value


class MailDraftSerializer(ApiModelSerializer):
    """A draft and where its last save stands."""

    account = SummaryField(MailAccountSummarySerializer, read_only=True)
    progress = serializers.SerializerMethodField(
        help_text="1 once the newest version is on the server, null before."
    )
    error = serializers.SerializerMethodField(
        help_text="Why the last save did not reach the server, null when it did."
    )
    failure = serializers.SerializerMethodField(
        help_text=(
            "The same reason as a code. `unreachable` is tried again by itself, "
            "`incomplete` left the newest version on the server next to older "
            "copies, the others wait for another save."
        )
    )
    copy = MailMessageSummarySerializer(
        read_only=True,
        allow_null=True,
        help_text=(
            "The copy in the Drafts folder the last save left, null until one "
            "is stored. A save replaces it with another, under another uuid."
        ),
    )

    class Meta:
        model = MailDraft
        fields = [
            "uuid",
            "account",
            "status",
            "progress",
            "error",
            "failure",
            "copy",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_progress(self, draft):
        return 1.0 if draft.status == MailDraft.Status.COMPLETED else None

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_error(self, draft):
        return draft.get_failure_display() if draft.failure else None

    @extend_schema_field(
        serializers.ChoiceField(choices=MailDraft.Failure.choices, allow_null=True)
    )
    def get_failure(self, draft):
        return draft.failure or None


class SaveAttachmentToFilesSerializer(serializers.Serializer):
    folder = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The folder to save into; the root of the caller's files without it.",
    )

    def validate_folder(self, value):
        """The folder as a row the caller may create files in. One out of
        reach is refused in the words a nonexistent one gets."""
        if value is None:
            return None
        from workspace.files.models import File
        from workspace.files.queries import accessible_files_q, can_create_in

        user = self.context["request"].user
        folder = File.objects.filter(accessible_files_q(user), uuid=value).first()
        if folder is None or not can_create_in(user, folder):
            raise unreachable()
        return folder


class MailCorrespondentSerializer(ApiModelSerializer):
    account = SummaryField(MailAccountSummarySerializer, read_only=True)
    message_count = serializers.IntegerField(
        read_only=True,
        help_text=(
            "Messages of the account sent by or to the address, each counted "
            "once whatever the folders holding it. Spam and drafts are left out."
        ),
    )

    class Meta:
        model = MailCorrespondent
        fields = [
            "uuid",
            "account",
            "email",
            "name",
            "message_count",
            "last_message_at",
        ]
        read_only_fields = fields


class MailTrustedSenderSerializer(ApiModelSerializer):
    class Meta:
        model = MailTrustedSender
        fields = ["email", "created_at"]


class RecipientQuerySerializer(serializers.Serializer):
    q = serializers.CharField(min_length=2, help_text="At least two characters.")
    account = serializers.UUIDField(
        required=False, help_text="Only derive the history from this account."
    )


class _RecipientEmailSerializer(serializers.Serializer):
    value = serializers.CharField()
    type = serializers.CharField(allow_blank=True)


class RecipientSerializer(serializers.Serializer):
    """Someone a message could be written to."""

    type = serializers.ChoiceField(
        choices=["person", "account", "history"],
        help_text=(
            "`person` for the address book, `account` for a workspace "
            "account, `history` for a correspondent of past messages."
        ),
    )
    name = serializers.CharField(allow_blank=True)
    emails = _RecipientEmailSerializer(many=True)
    person = serializers.UUIDField(
        allow_null=True, help_text="The person of the address book, for that type."
    )
    user = UserSummarySerializer(allow_null=True)
    avatar_url = serializers.CharField(allow_null=True)
    count = serializers.IntegerField(
        help_text="Messages exchanged with a correspondent of the history; 0 otherwise."
    )


# --- rules -----------------------------------------------------------------------


def _validate_conditions(value):
    # Catch SchemaError and surface a clean, user-facing message rather than
    # the raw Pydantic exception text (which would expose internal validator
    # paths and is flagged by CodeQL as information exposure).
    try:
        node = parse_conditions(value)
        validate_tree_limits(node)
    except SchemaError:
        raise serializers.ValidationError(
            _(
                "Invalid conditions: check field, op and value formats, and that "
                "the tree depth and total leaf count are within limits."
            )
        ) from None
    if has_blank_value(node):
        raise serializers.ValidationError(
            _("Give each text condition a value to look for.")
        )
    # Before unreadable_pattern compiles: the compilation is what a costly
    # pattern turns against the process.
    pattern = costly_pattern(node)
    if pattern is not None:
        raise serializers.ValidationError(
            _("This regular expression is too long or too complex: %(pattern)s")
            % {"pattern": pattern}
        )
    pattern = unreadable_pattern(node)
    if pattern is not None:
        raise serializers.ValidationError(
            _("This is not a valid regular expression: %(pattern)s")
            % {"pattern": pattern}
        )
    return value


def _validate_actions(value):
    try:
        parsed = parse_actions(value)
    except SchemaError:
        raise serializers.ValidationError(
            _(
                "Invalid actions: check that each action has a valid type and "
                "the required label_id or folder_id when applicable."
            )
        ) from None
    if not parsed:
        raise serializers.ValidationError(_("at least one action is required"))
    return value


@extend_schema_field({"type": "object", "additionalProperties": True})
class ConditionsField(serializers.JSONField):
    """A tree of conditions: groups (`all`, `any`, `not`) over leaves."""

    def __init__(self, **kwargs):
        super().__init__(validators=[_validate_conditions], **kwargs)


@extend_schema_field(
    {"type": "array", "items": {"type": "object", "additionalProperties": True}}
)
class ActionsField(serializers.JSONField):
    """What a rule does to a message that matches, in order."""

    def __init__(self, **kwargs):
        super().__init__(validators=[_validate_actions], **kwargs)


class MailRuleSerializer(_ReadOnlyOnceSet, ApiModelSerializer):
    account = SummaryField(
        MailAccountSummarySerializer,
        queryset=MailAccount.objects.all(),
        narrow=_own_accounts,
    )
    is_final = serializers.BooleanField(
        source="stop_processing",
        required=False,
        help_text="Whether a message this rule matches skips the rules after it.",
    )
    conditions = ConditionsField()
    actions = ActionsField()
    fixed_fields = ("account",)

    class Meta:
        model = MailRule
        fields = [
            "uuid",
            "account",
            "name",
            "is_enabled",
            "position",
            "is_final",
            "conditions",
            "actions",
            "last_matched_at",
            "match_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "uuid",
            "position",
            "last_matched_at",
            "match_count",
            "created_at",
            "updated_at",
        ]


class MailRuleApplySerializer(serializers.Serializer):
    folder = SummaryField(
        MailFolderSummarySerializer,
        queryset=MailFolder.objects.all(),
        narrow=_own_folders,
    )
    is_dry_run = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Count what the rule would match without applying it.",
    )


class MailRuleApplyResultSerializer(serializers.Serializer):
    scanned = serializers.IntegerField(help_text="Messages read, the most recent.")
    total = serializers.IntegerField(help_text="Messages the folder holds.")
    matched = serializers.IntegerField()
    applied = serializers.IntegerField()
    imap_failed = serializers.IntegerField(help_text="Actions the mail server refused.")
    is_capped = serializers.BooleanField(
        source="capped", help_text="Whether the folder holds more than was read."
    )


class MailRuleTestSerializer(serializers.Serializer):
    message = serializers.UUIDField()
    rule = serializers.UUIDField(required=False)
    conditions = ConditionsField(required=False)

    def validate(self, attrs):
        if "rule" not in attrs and "conditions" not in attrs:
            raise serializers.ValidationError(
                {"rule": [_("Name a rule, or give conditions to try.")]}
            )
        return attrs


class MailRuleTestResultSerializer(serializers.Serializer):
    is_match = serializers.BooleanField()


class _LoggedMessageSerializer(ApiModelSerializer):
    class Meta:
        model = MailMessage
        fields = ["uuid", "subject"]


class MailRuleLogSerializer(ApiModelSerializer):
    rule_name = serializers.CharField(
        source="rule_name_snapshot", help_text="The rule's name when it ran."
    )
    message = _LoggedMessageSerializer()
    actions_applied = serializers.JSONField()
    created_at = InstantField()

    class Meta:
        model = MailRuleLog
        fields = ["uuid", "rule_name", "message", "actions_applied", "created_at"]
