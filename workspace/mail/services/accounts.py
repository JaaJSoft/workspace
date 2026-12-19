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


# With the password, what decides whether the servers let the account in: a
# change to one of them is tried before it is kept.
CONNECTION_FIELDS = frozenset(
    {
        "imap_host",
        "imap_port",
        "imap_use_ssl",
        "smtp_host",
        "smtp_port",
        "smtp_use_tls",
        "username",
    }
)


class ConnectionRefused(Exception):
    """A server did not let the account in: nothing was saved."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message


def create_account(owner, values):
    """Add an account for *owner* from validated *values*, password included.

    Raises ``ConnectionRefused``, saving nothing, when a server does not let
    the account in.
    """
    values = dict(values)
    password = values.pop("password")
    account = MailAccount(owner=owner, **values)
    account.set_password(password)
    _require_connection(account)
    # With the labels its post_save seeds.
    with transaction.atomic():
        account.save()
    return account


def update_account(account, values):
    """Write validated *values* on *account*: only the columns they name.

    A change to its servers or credentials is tried first, and raises
    ``ConnectionRefused``, saving nothing, when a server does not let the
    account in.
    """
    values = dict(values)
    password = values.pop("password", None)
    # The edit form sends every field back: only a value that differs counts.
    reconnects = bool(password) or any(
        field in CONNECTION_FIELDS and getattr(account, field) != value
        for field, value in values.items()
    )
    changed = list(values)
    for field, value in values.items():
        setattr(account, field, value)
    if password:
        account.set_password(password)
        changed.append("password_encrypted")
    if reconnects:
        _require_connection(account)
        changed += ["imap_error", "smtp_error", "last_checked_at"]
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


def _require_connection(account):
    """Try *account*, unsaved, on both servers and note on it that they let it
    in; raise ``ConnectionRefused`` for the first one that does not."""
    for protocol, error in _try_servers(account, stop_at_refusal=True).items():
        if error is _REFUSED:
            raise ConnectionRefused(
                _(
                    "The %(protocol)s server did not let this account in. Check "
                    "its address, its port, the username and the password."
                )
                % {"protocol": protocol.upper()}
            )
        if error is not None:
            raise ConnectionRefused(error)
    account.imap_error = None
    account.smtp_error = None
    account.last_checked_at = timezone.now()


# A server that refused, for a reason only the log keeps.
_REFUSED = object()


def _try_servers(account, stop_at_refusal=False):
    """What each server answered *account*: None when it let it in, the
    guard's own message for a server mail may not call, ``_REFUSED`` otherwise."""
    from .imap_connection import test_imap_connection
    from .smtp import test_smtp_connection

    found = dict.fromkeys(("imap", "smtp"))
    for protocol, probe in (
        ("imap", test_imap_connection),
        ("smtp", test_smtp_connection),
    ):
        try:
            ok, error = probe(account)
        except UnsafeUrl as refusal:
            # The guard writes its own message, safe to show as it is.
            found[protocol] = str(refusal.user_message)[:ERROR_MAX_LENGTH]
        else:
            if error:
                logger.warning(
                    "%s test failed for %s: %s",
                    protocol.upper(),
                    scrub(account.email),
                    scrub(error),
                )
            # What the server said can name hosts and internals: not shown.
            found[protocol] = None if ok else _REFUSED
        if stop_at_refusal and found[protocol] is not None:
            break
    return found


def check_account(account):
    """Try *account* on its IMAP and SMTP servers and keep what each answered.

    ``imap_error`` and ``smtp_error`` are null for a server that let the
    account in. The check succeeds whatever it finds: the answer is on the
    account.
    """
    found = {
        protocol: _("Connection failed") if error is _REFUSED else error
        for protocol, error in _try_servers(account).items()
    }
    account.imap_error = found["imap"]
    account.smtp_error = found["smtp"]
    account.last_checked_at = timezone.now()
    account.save(update_fields=["imap_error", "smtp_error", "last_checked_at"])
    return account
