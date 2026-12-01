"""Connection lifecycle: create, re-test, update, browse.

Nothing is persisted before the remote has answered once with the given
credentials - a connection row always describes something that worked.
"""

import logging

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from workspace.common.logging import scrub
from workspace.common.url_guard import check_remote_url

from ..errors import REPORTED_ERRORS, ImportsError
from ..models import ImportConnection, ImportJob
from ..providers.base import KIND_CONTACTS
from ..providers.registry import provider_registry
from .network_policy import imports_network_policy

logger = logging.getLogger(__name__)


class UnknownProvider(ImportsError):
    pass


class ConnectionBusy(ImportsError):
    pass


class UnsupportedKind(ImportsError):
    pass


def get_available_provider(slug: str):
    provider = provider_registry.get(slug)
    if provider is None or not provider.is_available():
        raise UnknownProvider(_("Unknown provider '%(slug)s'.") % {"slug": slug})
    return provider


def create_connection(owner, *, provider, name, base_url, username, secret):
    """Build, verify and save a credentials-based connection.

    Raises ``UnknownProvider``, ``UnsafeUrl`` or ``ProviderError``; nothing is
    written in those cases.
    """
    prov = get_available_provider(provider)
    connection = ImportConnection(
        owner=owner,
        provider=prov.slug,
        name=name,
        base_url=prov.normalize_base_url(base_url, username),
        username=username,
    )
    connection.set_secret(secret)
    check_remote_url(connection.base_url, imports_network_policy())
    connection.capabilities = prov.test_connection(connection)
    connection.last_checked_at = timezone.now()
    connection.save()
    return connection


def update_connection(
    connection, *, name=None, base_url=None, username=None, secret=None
):
    """Apply the given fields; any credential change is verified against the
    remote before it is saved (the name alone is not)."""
    prov = get_available_provider(connection.provider)
    written = ["updated_at"]
    credentials_changed = False
    if name is not None:
        connection.name = name
        written.append("name")
    if username is not None:
        connection.username = username
        credentials_changed = True
    if base_url is not None:
        credentials_changed = True
    if secret is not None:
        connection.set_secret(secret)
        credentials_changed = True
    if credentials_changed:
        connection.base_url = prov.normalize_base_url(
            base_url or connection.base_url, connection.username
        )
        check_remote_url(connection.base_url, imports_network_policy())
        connection.capabilities = prov.test_connection(connection)
        connection.last_checked_at = timezone.now()
        connection.last_error = ""
        # The remote answered for the three credentials together: written together,
        # or two overlapping edits store a pair neither of them tested.
        written += [
            "username",
            "secret_encrypted",
            "base_url",
            "capabilities",
            "last_checked_at",
            "last_error",
        ]
    connection.save(update_fields=written)
    return connection


def test_connection(connection):
    """Re-check a stored connection, refreshing its capabilities. A check the
    remote fails is no error of the caller's: it is recorded on the row, in
    ``last_error``, and the connection is answered either way.

    The check describes the credentials it loaded, so it is written only
    while they are still the ones stored: an edit that changed them while
    the remote answered keeps the result of its own check, and the
    connection is answered as stored. Raises
    ``ImportConnection.DoesNotExist`` when it was deleted meanwhile.
    """
    tested = {
        "username": connection.username,
        "base_url": connection.base_url,
        "secret_encrypted": connection.secret_encrypted,
    }
    try:
        prov = get_available_provider(connection.provider)
        changes = {"capabilities": prov.test_connection(connection), "last_error": ""}
    except REPORTED_ERRORS as exc:
        changes = {"last_error": exc.user_message}
        logger.info(
            "Import connection %s failed its check: %s",
            connection.pk,
            scrub(exc.user_message),
        )
    now = timezone.now()
    changes["last_checked_at"] = now
    written = ImportConnection.objects.filter(pk=connection.pk, **tested).update(
        **changes, updated_at=now
    )
    if not written:
        connection.refresh_from_db()
        return connection
    for name, value in changes.items():
        setattr(connection, name, value)
    connection.updated_at = now
    return connection


def browse_files(connection, path):
    """List one level of the connection's file tree, folders first."""
    prov = get_available_provider(connection.provider)
    source = prov.file_source(connection)
    try:
        entries = list(source.list_dir(path or source.ROOT_PATH))
    finally:
        source.close()
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries


def browse_address_books(connection):
    """The connection's address books, by name."""
    prov = get_available_provider(connection.provider)
    if KIND_CONTACTS not in prov.kinds:
        raise UnsupportedKind(
            _("%(provider)s does not provide contacts.") % {"provider": prov.name}
        )
    source = prov.contact_source(connection)
    try:
        books = list(source.address_books())
    finally:
        source.close()
    books.sort(key=lambda book: book.name.lower())
    return books


def delete_connection(connection):
    """Remove the connection and its job history. Refused while a job is
    live: cascading the delete under a running worker leaves it writing
    items for a job that no longer exists."""
    with transaction.atomic():
        # Same row lock as create_job: a job cannot slip in between the check
        # and the cascade.
        locked = (
            ImportConnection.objects.select_for_update()
            .filter(pk=connection.pk)
            .first()
        )
        if locked is None:
            return
        if locked.jobs.filter(
            status__in=[ImportJob.Status.PENDING, ImportJob.Status.RUNNING]
        ).exists():
            raise ConnectionBusy(
                _(
                    "An import is running on this connection - stop it before "
                    "removing the connection."
                )
            )
        locked.delete()
