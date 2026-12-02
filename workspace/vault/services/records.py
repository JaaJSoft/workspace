"""Storing a signed record: only what was verified, only where it was read.

A vault, a folder, a tag and an entry each carry ``metadata_sig``, the
signature of their own attributes. The server cannot produce one, so every
change arrives signed by the browser, over the record as it will be stored.
"""

from contextlib import contextmanager

from django.db import IntegrityError, transaction
from django.utils import timezone

from .attestation import AttestationError
from .metadata import verify_record


class SignatureRefused(Exception):
    """The signature sent does not cover the record about to be stored.

    A forged one and one made over a record that changed since the browser
    read it look the same from here: both sign other values.
    """


class RecordChanged(Exception):
    """The record no longer carries the signature this write was made against:
    someone else wrote it since."""


class UuidTaken(Exception):
    """A row already holds the uuid a new record was minted under.

    The uuid is the client's: it is bound into the keys and the signature
    before the request exists. A request sent again after its answer was lost
    lands here, instead of creating a twin or overwriting a row that may not
    even be the caller's.
    """


@contextmanager
def minting():
    """Insert a record under the uuid its client chose, or raise ``UuidTaken``."""
    try:
        with transaction.atomic():
            yield
    except IntegrityError:
        raise UuidTaken from None


def verify_signature(payload, identity, signature):
    """Raise ``SignatureRefused`` unless *signature* is *identity*'s over *payload*."""
    try:
        verify_record(payload, identity.sig_public, signature)
    except AttestationError:
        raise SignatureRefused from None


def expect_signature(row, expected):
    """Raise ``RecordChanged`` unless *row* still carries the signature its
    client read it with."""
    if row.metadata_sig != expected:
        raise RecordChanged


def store_signed(row, columns, *, read_signature, touch=True):
    """Write *columns* of *row*, provided it still carries *read_signature*.

    The signature sent was checked against the row as it was read. A write
    that landed since then changed the row and its signature with it, and
    storing over it would publish a signature made for other values.

    *touch* is False for a write nobody made to the row itself: it then keeps
    the date it was last edited.
    """
    model = type(row)
    values = {
        model._meta.get_field(name).attname: getattr(
            row, model._meta.get_field(name).attname
        )
        for name in columns
    }
    if touch and any(
        field.name == "updated_at" for field in model._meta.concrete_fields
    ):
        row.updated_at = values["updated_at"] = timezone.now()
    written = model.objects.filter(pk=row.pk, metadata_sig=read_signature).update(
        **values
    )
    if not written:
        raise RecordChanged
