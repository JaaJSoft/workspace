"""What every view of the vault API shares: no caching, no secret in a
traceback, and one wording per refusal."""

from contextlib import contextmanager

from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from rest_framework.exceptions import PermissionDenied, ValidationError

from workspace.common.exceptions import Conflict
from workspace.common.mixins import CacheControlMixin

from ..actions import VaultActionRegistry
from ..models import VaultRole
from ..queries import active_identity, reachable_vault
from ..services.entries import UnknownFolder, UnknownTag, Unstorable
from ..services.folders import FolderInsideItself, UnknownParent
from ..services.records import RecordChanged, SignatureRefused, UuidTaken
from ..services.removals import ENTRIES_DIFFER, SUBFOLDER_LEFT_OUT, ContentsChanged
from ..types import schema_for

# Every body field of the module that holds ciphertext, a key or a signature,
# and the keys they nest under, so a traceback cannot render one from a frame
# this module never wrote.
SENSITIVE_BODY_FIELDS = (
    "data",
    "encrypted_description",
    "encrypted_name",
    "encrypted_notes",
    "entries",
    "expected_sig",
    "expected_wrapped_kex_priv",
    "fields",
    "items",
    "kdf_params",
    "kex_public",
    "metadata_sig",
    "sig_over_kex_pub",
    "sig_public",
    "wrapped_kex_priv",
    "wrapped_key",
    "wrapped_key_expected",
    "wrapped_sig_priv",
)


class VaultApiMixin(CacheControlMixin):
    cache_no_store = True

    @method_decorator(sensitive_post_parameters(*SENSITIVE_BODY_FIELDS))
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)


def require_identity(user):
    """The caller's finished account, without which nothing can be signed."""
    identity = active_identity(user)
    if identity is None:
        raise Conflict(_("Set up your vault account first."))
    return identity


def owner_only():
    return PermissionDenied(_("Only the owner of the vault can do this."))


@contextmanager
def refusals(read_again=None):
    """Answer what a service refused, in words chosen here.

    Never an exception's own text: that is a path from the server's internals
    to a response body, and a value the caller chose must not travel back out
    inside an error.

    *read_again* is the view's own lookup of the row being changed. A row
    that left since it was read is then answered by that lookup, like one
    that was never there, and only one that is still there earns the 409.
    """
    try:
        yield
    except SignatureRefused:
        raise ValidationError(
            {"metadata_sig": [_("The signature does not verify.")]}
        ) from None
    except RecordChanged:
        if read_again is not None:
            read_again()
        raise Conflict(_("This changed since it was read. Read it again.")) from None
    except UuidTaken:
        raise Conflict(_("A row with this uuid already exists.")) from None
    except UnknownFolder:
        raise ValidationError(
            {"folder": [_("This folder does not exist in this vault.")]}
        ) from None
    except UnknownParent:
        raise ValidationError(
            {"parent": [_("This folder does not exist in this vault.")]}
        ) from None
    except UnknownTag:
        raise ValidationError(
            {"tags": [_("A tag does not exist in this vault.")]}
        ) from None
    except FolderInsideItself:
        raise ValidationError(
            {"parent": [_("A folder cannot sit inside itself.")]}
        ) from None
    except Unstorable:
        raise ValidationError(
            {"detail": _("The entry could not be validated.")}
        ) from None


def offers(action_id, user, entry, role):
    """Whether the registry offers *action_id* on *entry* for *role*.

    Only the action that declares it gets present_fields, because building
    it means reading the entry's field rows: restore and delete_forever
    never look, and a whole trash destroyed in one call would otherwise pull
    every ciphertext it holds to answer a question nobody asked. The others
    get None rather than an empty set, so an action that grew a use for it
    without declaring one raises instead of quietly hiding itself.
    """
    action = VaultActionRegistry.get(action_id)
    reads_fields = action is not None and action.reads_present_fields
    return VaultActionRegistry.is_action_available(
        action_id,
        user,
        entry,
        role=role,
        trashed=entry.deleted_at is not None,
        schema=schema_for(entry.type, default=()),
        # Iterating the manager rather than values_list, which would ignore a
        # prefetched cache and query again.
        present_fields=(
            frozenset(field.field_id for field in entry.fields.all())
            if reads_fields
            else None
        ),
    )


def named_vault(user, uuid):
    """The vault a body names, refused like one that does not exist when the
    caller cannot open it."""
    vault = reachable_vault(user, uuid)
    if vault is None:
        raise ValidationError({"vault": [_("This vault does not exist.")]})
    return vault


def require_action(action_id, user, entry, role):
    """Refuse unless the registry offers *action_id* on *entry*: 403 to a
    role that may never take it, 409 when the trash is what stands in the way."""
    if offers(action_id, user, entry, role):
        return
    action = VaultActionRegistry.get(action_id)
    owners_only = action.min_role == VaultRole.OWNER
    if role is None or (owners_only and role != VaultRole.OWNER):
        raise owner_only() if owners_only else PermissionDenied()
    if entry.deleted_at is None:
        raise Conflict(_("This entry is not in the trash."))
    raise Conflict(_("This entry is in the trash."))


@contextmanager
def removal_refusals(entries_differ, read_again=None):
    """Answer what the deletion of folders or tags refused. *entries_differ*
    words the case of entries that are not the ones the deletion changes.

    *read_again* is the view's own lookup of the one row a plain DELETE
    names: gone since that lookup, it is answered like one never there."""
    try:
        yield
    except SignatureRefused:
        raise ValidationError(
            {"data": {"entries": [_("An entry signature does not verify.")]}}
        ) from None
    except ContentsChanged as refusal:
        if refusal.reason == ENTRIES_DIFFER:
            raise Conflict(entries_differ) from None
        if refusal.reason == SUBFOLDER_LEFT_OUT:
            raise Conflict(
                _("Name every subfolder of the folders to delete.")
            ) from None
        if read_again is not None:
            read_again()
        raise Conflict(_("An entry changed while the deletion was running.")) from None


def resigned_entries(data):
    return {entry["uuid"]: entry["metadata_sig"] for entry in data["entries"]}
