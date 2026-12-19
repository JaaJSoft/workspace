"""A person's mail accounts: adding one, changing one, removing one, and
trying it on its servers."""

import logging

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from workspace.common.logging import scrub
from workspace.common.url_guard import UnsafeUrl

from ..models import MailAccount, MailLabel
from .counts import refresh_label_counts

logger = logging.getLogger(__name__)

ERROR_MAX_LENGTH = MailAccount._meta.get_field("imap_error").max_length


def create_account(owner, values):
    """Add an account for *owner* from validated *values*, password included."""
    values = dict(values)
    password = values.pop("password")
    account = MailAccount(owner=owner, **values)
    account.set_password(password)
    # With the labels its post_save seeds.
    with transaction.atomic():
        account.save()
    return account


def update_account(account, values):
    """Write validated *values* on *account*: only the columns they name."""
    values = dict(values)
    password = values.pop("password", None)
    changed = list(values)
    for field, value in values.items():
        setattr(account, field, value)
    if password:
        account.set_password(password)
        changed.append("password_encrypted")
    account.save(update_fields=[*changed, "updated_at"])
    return account


def delete_account(account):
    """Remove *account* with what is kept of it here.

    Its messages go with it, and so do their places in the owner's labels,
    which outlive the account: those are counted again.
    """
    with transaction.atomic():
        account.delete()
        refresh_label_counts(MailLabel.objects.filter(owner_id=account.owner_id))


def check_account(account):
    """Try *account* on its IMAP and SMTP servers and keep what each answered.

    ``imap_error`` and ``smtp_error`` are null for a server that let the
    account in. The check succeeds whatever it finds: the answer is on the
    account.
    """
    from .imap_connection import test_imap_connection
    from .smtp import test_smtp_connection

    found = {}
    for protocol, probe in (
        ("imap", test_imap_connection),
        ("smtp", test_smtp_connection),
    ):
        try:
            ok, error = probe(account)
        except UnsafeUrl as refusal:
            # The guard writes its own message, safe to show as it is.
            found[protocol] = str(refusal.user_message)[:ERROR_MAX_LENGTH]
            continue
        if error:
            logger.warning(
                "%s test failed for %s: %s",
                protocol.upper(),
                scrub(account.email),
                scrub(error),
            )
        # What the server said can name hosts and internals: not shown.
        found[protocol] = None if ok else _("Connection failed")
    account.imap_error = found["imap"]
    account.smtp_error = found["smtp"]
    account.last_checked_at = timezone.now()
    account.save(update_fields=["imap_error", "smtp_error", "last_checked_at"])
    return account
