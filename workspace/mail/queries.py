from django.db.models import Prefetch

from .models import (
    MailAccount,
    MailAttachment,
    MailCorrespondent,
    MailExtraction,
    MailFolder,
    MailLabel,
    MailMessage,
    MailMessageLabel,
    MailRule,
    MailRuleLog,
    MailTrustedSender,
)


def user_accounts(user):
    """The mail accounts the user owns."""
    return MailAccount.objects.filter(owner=user)


def user_account_ids(user):
    """Return mail account UUIDs owned by the user."""
    return user_accounts(user).values_list("uuid", flat=True)


def reachable_account(user, uuid):
    """The user's mail account with that UUID, or None."""
    return user_accounts(user).filter(uuid=uuid).first()


def user_folders(user):
    """Folders of the user's accounts, aliases and hidden ones included."""
    return MailFolder.objects.filter(account_id__in=user_account_ids(user))


def user_labels(user):
    """The user's labels, which hold messages of every account they have."""
    return MailLabel.objects.filter(owner=user)


def user_messages(user):
    """Messages of the user's accounts, soft-deleted ones included."""
    return MailMessage.objects.filter(account_id__in=user_account_ids(user))


def user_correspondents(user):
    """Addresses the user's accounts exchanged messages with, one row per account."""
    return MailCorrespondent.objects.filter(account_id__in=user_account_ids(user))


def user_rules(user):
    """Rules of the user's accounts."""
    return MailRule.objects.filter(account_id__in=user_account_ids(user))


def live_messages(user):
    """The user's messages that were not deleted: what a list shows."""
    return user_messages(user).filter(deleted_at__isnull=True)


def message_rows(messages):
    """*messages* with what serializing one takes loaded, and without the
    bodies, which only ``/body`` reads."""
    return (
        messages.select_related("account", "folder")
        .defer("body_text", "body_html")
        .prefetch_related(
            "attachments",
            Prefetch(
                "message_labels",
                queryset=MailMessageLabel.objects.select_related("label").order_by(
                    "label__position", "label__name"
                ),
            ),
            Prefetch(
                "extractions",
                queryset=MailExtraction.objects.filter(
                    status=MailExtraction.Status.DETECTED
                ).prefetch_related("target"),
                to_attr="detected_extractions",
            ),
        )
    )


def user_attachments(user):
    """The attachments of the user's messages."""
    return MailAttachment.objects.filter(message__account_id__in=user_account_ids(user))


def user_extractions(user):
    """What was extracted from the user's messages."""
    return MailExtraction.objects.filter(
        mail_message__account_id__in=user_account_ids(user)
    )


def user_rule_logs(user):
    """The runs of the user's rules."""
    return MailRuleLog.objects.filter(rule__account_id__in=user_account_ids(user))


def user_trusted_senders(user):
    """The senders whose remote images the user lets load."""
    return MailTrustedSender.objects.filter(owner=user)


def reachable_message(user, uuid):
    """The user's non-deleted message with that UUID, or None."""
    return (
        user_messages(user)
        .select_related("account", "folder")
        .filter(uuid=uuid, deleted_at__isnull=True)
        .first()
    )


def resolve_reachable_attachments(user, attachment_uuids):
    """Resolve *attachment_uuids* to the user's own MailAttachment rows, or None.

    Deduplicates the input and keeps its order. Returns None as soon as one
    uuid is unknown or belongs to a message of someone else's account:
    callers attach all-or-nothing and must not tell the two apart.
    """
    attachment_uuids = list(dict.fromkeys(attachment_uuids))
    if not attachment_uuids:
        return []
    by_uuid = {
        attachment.uuid: attachment
        for attachment in MailAttachment.objects.filter(
            uuid__in=attachment_uuids,
            message__account_id__in=user_account_ids(user),
        )
    }
    if len(by_uuid) != len(attachment_uuids):
        return None
    return [by_uuid[uuid] for uuid in attachment_uuids]


def canonical_folder(folder):
    """The folder a merge group is keyed on.

    Identity for a folder that is not an alias, so callers never branch.
    """
    return folder.alias_of or folder


def canonical_folder_id(folder):
    """The group's key without fetching the canonical row.

    For hot loops (batch moves) where `canonical_folder` would cost one
    query per message.
    """
    return folder.alias_of_id or folder.pk


def folder_group_ids(folder):
    """UUIDs of `folder`'s canonical folder and every folder merged into it.

    Resolves an alias argument to its canonical first: URLs, saved rules and
    AI tool calls carry folder UUIDs captured before a merge, and they have
    to keep addressing the whole group rather than half of it.
    """
    root = canonical_folder(folder)
    return [
        root.pk,
        *MailFolder.objects.filter(alias_of=root).values_list("uuid", flat=True),
    ]


def merged_group_ids(folders):
    """UUIDs of the merge groups *folders* belong to, whichever member each is.

    Ids rather than a condition on the joined folder table, which no index
    of the messages can serve.
    """
    roots = {folder.alias_of_id or folder.pk for folder in folders}
    merged = MailFolder.objects.filter(alias_of__in=roots).values_list(
        "uuid", flat=True
    )
    return [*roots, *merged]


def special_folder(account, folder_type):
    """The account's canonical folder of that type, or None.

    Restricted to canonicals: with a duplicate pair sharing a folder_type,
    an unrestricted `.first()` resolves through Meta.ordering and files mail
    into whichever name sorts first alphabetically.
    """
    return MailFolder.objects.filter(
        account=account, folder_type=folder_type, alias_of__isnull=True
    ).first()
