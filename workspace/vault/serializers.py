"""Serializers for the vault account, the vaults and what they hold.

Every opaque field is validated on shape alone. The server cannot tell a
wrapped private key from any other base64url text, and it must not pretend
otherwise: what it can enforce is presence, non-emptiness, and that the KDF
algorithm and parameters are ones the suite manifest declares. It also refuses
a ciphertext whose header names a format or AEAD it does not know, or a nonce
length that AEAD does not declare.

A relation reads as a bare uuid, never as a small object: the server can
display nothing of a vault, a folder or a tag, whose names are ciphertext, and
the value goes as it is into the payload the browser signs.
"""

import regex
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import ApiModelSerializer

from .models import (
    AccountIdentity,
    EntryType,
    Vault,
    VaultEntry,
    VaultFolder,
    VaultTag,
)
from .services import suites
from .services.attestation import AttestationError, decode_base64url
from .services.fields import qualify_field_id


class _AccountKdfMixin:
    """The algorithm and its parameters are checked together: the bounds a
    parameter must fall in belong to the algorithm the manifest declares.

    The bounds are the manifest's, not today's values, so the cost can rise
    without a data migration - and a cost no browser can allocate is refused
    before it becomes an account that never unlocks again.
    """

    def validate(self, attrs):
        try:
            suites.check_kdf_algo(attrs["kdf_algo"])
        except ValueError as exc:
            raise serializers.ValidationError(
                {"kdf_algo": [_("This key derivation algorithm is not supported.")]}
            ) from exc
        try:
            suites.check_account_kdf(attrs["kdf_algo"], attrs["kdf_params"])
        except ValueError as exc:
            raise serializers.ValidationError(
                {
                    "kdf_params": [
                        _("These key derivation parameters are not supported.")
                    ]
                }
            ) from exc
        return attrs


def validate_base64url(value):
    """The one shape the server can check on a value it cannot open.

    Without it, a client bug stores something that is not a ciphertext at all,
    and the account only finds out at unlock time - when there is nothing left
    to do about it. Returns early on a falsy value: a field that allows blank
    (an optional encrypted description) has already decided the empty string
    is a valid value, and there is nothing to decode.
    """
    if not value:
        return value
    try:
        decode_base64url(value)
    except AttestationError as exc:
        raise serializers.ValidationError(_("This must be base64url text.")) from exc
    return value


def validate_ciphertext(value):
    """base64url, then a wire header this server knows how to store."""
    if not value:
        return value
    validate_base64url(value)
    try:
        suites.check_ciphertext(decode_base64url(value))
    except suites.UnsupportedCiphertext as exc:
        raise serializers.ValidationError(
            _("This ciphertext header is not supported.")
        ) from exc
    return value


_OPAQUE_MAX_LENGTH = 4096


class _OpaqueField(serializers.CharField):
    """base64url text the server stores and can never open."""

    def __init__(self, **kwargs):
        kwargs.setdefault("allow_blank", False)
        kwargs.setdefault("trim_whitespace", False)
        kwargs.setdefault("max_length", _OPAQUE_MAX_LENGTH)
        kwargs.setdefault("validators", [validate_base64url])
        super().__init__(**kwargs)


class _CiphertextField(_OpaqueField):
    """A value sealed in the wire format: the server cannot open it, but it can
    refuse a header no client will ever read."""

    def __init__(self, **kwargs):
        kwargs.setdefault("validators", [validate_ciphertext])
        super().__init__(**kwargs)


class _SignedWrite(serializers.Serializer):
    """A write of a signed record: whatever it changes, it carries the
    signature of the record as it will be stored. The server rebuilds the
    payload from the columns it is about to write and checks it."""

    metadata_sig = _OpaqueField()
    # Never left out, in a partial update either.
    always_required = ("metadata_sig",)

    def validate(self, attrs):
        missing = {
            name: [self.fields[name].error_messages["required"]]
            for name in self.always_required
            if name not in attrs
        }
        if missing:
            raise serializers.ValidationError(missing)
        return attrs


class _SignedUpdate(_SignedWrite):
    """A change to a signed record, against the record its client read.

    ``expected_sig`` is the signature that record carried. The change lands
    only while the stored row still carries it, so two clients that read the
    same record cannot write over each other, whichever fields they change.
    The body is laid over the stored columns before ``metadata_sig`` is
    checked, so a partial update signs the whole record all the same.
    """

    expected_sig = _OpaqueField()
    always_required = ("expected_sig", "metadata_sig")


class AccountSerializer(ApiModelSerializer):
    class Meta:
        model = AccountIdentity
        fields = [
            "uuid",
            "kdf_algo",
            "kdf_params",
            "kdf_salt",
            "kex_public",
            "sig_public",
            "wrapped_kex_priv",
            "wrapped_sig_priv",
            "sig_over_kex_pub",
            "previous_kdf_algo",
            "previous_kdf_params",
            "previous_wrapped_kex_priv",
            "previous_wrapped_sig_priv",
            "state",
            "updated_at",
        ]
        read_only_fields = fields


class AccountFinalizeSerializer(_AccountKdfMixin, serializers.Serializer):
    # The manifest decides which algorithms exist, not a choice list here.
    kdf_algo = serializers.CharField(max_length=16)
    kdf_params = serializers.JSONField()
    kex_public = _OpaqueField()
    sig_public = _OpaqueField()
    wrapped_kex_priv = _CiphertextField()
    wrapped_sig_priv = _CiphertextField()
    sig_over_kex_pub = _OpaqueField()


def _same_json_values(given, expected) -> bool:
    """Equality with types: True == 1 and 2.0 == 2 in Python, and a parameter
    sent as either would pass a plain comparison while naming another value to
    every reader that types it."""
    return (
        isinstance(given, dict)
        and given.keys() == expected.keys()
        and all(
            type(given[key]) is type(value) and given[key] == value
            for key, value in expected.items()
        )
    )


class AccountConfirmSerializer(serializers.Serializer):
    """The current envelope an unlock just opened, named by its sealed
    key-exchange key: a confirmation only clears the previous envelope while
    that is still the current one."""

    wrapped_kex_priv = _OpaqueField()


class AccountRotateSerializer(serializers.Serializer):
    """Every envelope written to an active account: the unlock re-wrap and the
    password change alike.

    Always the current suite - there is no rotation towards a superseded one -
    and always against the envelope the client read: ``expected_wrapped_kex_priv``
    is what turns a second tab's write into a 409 instead of an overwrite. The
    public keys and the salt are absent by design: a rotation re-seals the same
    private keys, and a regenerated salt would orphan every key wrap.
    """

    kdf_algo = serializers.CharField(max_length=16)
    kdf_params = serializers.JSONField()
    wrapped_kex_priv = _CiphertextField()
    wrapped_sig_priv = _CiphertextField()
    expected_wrapped_kex_priv = _OpaqueField()

    def validate(self, attrs):
        algo, params = suites.current_kdf()
        if attrs["kdf_algo"] != algo:
            raise serializers.ValidationError(
                {"kdf_algo": [_("This is not the current key derivation algorithm.")]}
            )
        if not _same_json_values(attrs["kdf_params"], params):
            raise serializers.ValidationError(
                {
                    "kdf_params": [
                        _("These are not the current key derivation parameters.")
                    ]
                }
            )
        for name in ("wrapped_kex_priv", "wrapped_sig_priv"):
            try:
                suites.check_envelope_ciphertext(decode_base64url(attrs[name]))
            except (suites.UnsupportedCiphertext, AttestationError) as exc:
                raise serializers.ValidationError(
                    {name: [_("This is not sealed under the current suite.")]}
                ) from exc
        return attrs


# The trailing anchor is \Z, not $: $ also matches before a final newline,
# and RegexField validates with search(), so an icon ending in one would
# pass a pattern that looks closed.
_ICON = regex.compile(r"^[a-z0-9-]{1,64}\Z")
# A vault's colour is a daisyUI role name, because the icon picker it shares
# with the rest of the application works in CSS classes.
_COLOR = regex.compile(r"^[a-z0-9-]{1,32}\Z")
# A tag's is the shared hex palette every other tag in the application
# already uses, so <tag-chip> and its colour picker are reusable as they
# are. Kept apart from the vault's rather than widened into it: one alphabet
# per vocabulary, and both are covered by metadata_sig - the day a row is
# signed, changing either means every client re-signing.
_TAG_COLOR = regex.compile(r"^(#[0-9a-f]{6}|[a-z0-9-]{1,32})\Z")


def validate_hpke_suite(value):
    """A suite the manifest declares, spelled the way its format spells it.
    Storing any other would produce a wrap nobody can open."""
    try:
        suites.check_hpke_suite(value)
    except ValueError as exc:
        raise serializers.ValidationError(
            _("This HPKE suite is not supported.")
        ) from exc
    return value


class VaultSerializer(ApiModelSerializer):
    """What the browser needs to open and verify a vault.

    ``owner_account_uuid`` is the owner's AccountIdentity UUID, not a user id:
    it is what the signed payload binds, and auth.User's integer primary key is
    enumerable and reassignable after a deletion.
    """

    owner_account_uuid = serializers.SerializerMethodField()
    wrapped_key = serializers.SerializerMethodField()
    hpke_suite = serializers.SerializerMethodField()
    # Live entries, annotated by the view: a count per row would put a listing
    # back on one query per vault.
    entry_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Vault
        fields = [
            "uuid",
            "owner_account_uuid",
            "encrypted_name",
            "encrypted_description",
            "icon",
            "color",
            "key_version",
            "is_favorite",
            "metadata_sig",
            "wrapped_key",
            "hpke_suite",
            "entry_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    @extend_schema_field({"type": "string", "format": "uuid", "nullable": True})
    def get_owner_account_uuid(self, vault):
        identity = getattr(vault.owner, "vault_identity", None)
        return str(identity.uuid) if identity else None

    def _own_wrap(self, vault):
        # The caller's wrap, prefetched by the view.
        return vault.own_wraps[0] if vault.own_wraps else None

    @extend_schema_field({"type": "string", "nullable": True})
    def get_wrapped_key(self, vault):
        wrap = self._own_wrap(vault)
        return wrap.wrapped_key if wrap else None

    @extend_schema_field({"type": "object", "nullable": True})
    def get_hpke_suite(self, vault):
        wrap = self._own_wrap(vault)
        return wrap.hpke_suite if wrap else None


class VaultUpdateSerializer(_SignedUpdate):
    encrypted_name = _CiphertextField()
    encrypted_description = _CiphertextField(allow_blank=True)
    icon = serializers.RegexField(_ICON)
    color = serializers.RegexField(_COLOR)
    is_favorite = serializers.BooleanField()


class VaultCreateSerializer(_SignedWrite):
    """The client mints the vault UUID: the HPKE info string binds it before
    the request is built, so the server cannot be the one to choose it."""

    uuid = serializers.UUIDField()
    encrypted_name = _CiphertextField()
    encrypted_description = _CiphertextField(allow_blank=True)
    icon = serializers.RegexField(_ICON)
    color = serializers.RegexField(_COLOR)
    # HPKE output, headerless: its agility lives in hpke_suite.
    wrapped_key = _OpaqueField()
    hpke_suite = serializers.JSONField(validators=[validate_hpke_suite])


class VaultFolderSerializer(ApiModelSerializer):
    class Meta:
        model = VaultFolder
        fields = [
            "uuid",
            "vault",
            "parent",
            "encrypted_name",
            "position",
            "metadata_sig",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class _FolderAttributes(serializers.Serializer):
    parent = serializers.UUIDField(allow_null=True, required=False, default=None)
    encrypted_name = _CiphertextField()
    # Capped rather than unbounded: it enters a PositiveIntegerField, and a
    # value above its range is a 500 from the database rather than a 400 here.
    position = serializers.IntegerField(min_value=0, max_value=100_000)


class VaultFolderUpdateSerializer(_FolderAttributes, _SignedUpdate):
    pass


class VaultFolderCreateSerializer(_FolderAttributes, _SignedWrite):
    uuid = serializers.UUIDField()
    vault = serializers.UUIDField()


class VaultTagSerializer(ApiModelSerializer):
    class Meta:
        model = VaultTag
        fields = [
            "uuid",
            "vault",
            "encrypted_name",
            "color",
            "metadata_sig",
            "created_at",
        ]
        read_only_fields = fields


class _TagAttributes(serializers.Serializer):
    encrypted_name = _CiphertextField()
    color = serializers.RegexField(_TAG_COLOR)


class VaultTagUpdateSerializer(_TagAttributes, _SignedUpdate):
    pass


class VaultTagCreateSerializer(_TagAttributes, _SignedWrite):
    uuid = serializers.UUIDField()
    vault = serializers.UUIDField()


def validate_field_map(value):
    """A mapping of stored field id to ciphertext, catalogue-checked."""
    if not isinstance(value, dict):
        raise serializers.ValidationError(_("This must be an object."))
    if len(value) > 64:
        raise serializers.ValidationError(_("An entry carries at most 64 fields."))
    for field_id, ciphertext in value.items():
        try:
            qualify_field_id(field_id)
        except ValueError as exc:
            # Fixed wording rather than the exception's: a field id is a value
            # the caller chose, and it must not travel back out inside an error.
            raise serializers.ValidationError(
                _(
                    "A field id must be a reserved identifier or a well-formed "
                    "custom: label."
                )
            ) from exc
        if not isinstance(ciphertext, str) or not ciphertext:
            raise serializers.ValidationError(
                _("A field value must be base64url text.")
            )
        # The same cap _OpaqueField applies: these values ride inside a JSON
        # object rather than as serializer fields, and must not escape it by
        # doing so.
        if len(ciphertext) > _OPAQUE_MAX_LENGTH:
            raise serializers.ValidationError(_("A field value is too long."))
        validate_ciphertext(ciphertext)
    return value


@extend_schema_field({"type": "object", "additionalProperties": {"type": "string"}})
class _FieldMapField(serializers.JSONField):
    """An entry's fields, each ciphertext under its field id."""

    def __init__(self, **kwargs):
        kwargs.setdefault("validators", [validate_field_map])
        super().__init__(**kwargs)

    def to_representation(self, value):
        if isinstance(value, dict):
            return value
        return {field.field_id: field.encrypted_value for field in value.all()}


class VaultEntrySerializer(ApiModelSerializer):
    fields = _FieldMapField(read_only=True)
    tags = serializers.SerializerMethodField()

    class Meta:
        model = VaultEntry
        fields = [
            "uuid",
            "vault",
            "type",
            "folder",
            "tags",
            "is_favorite",
            "encrypted_name",
            "encrypted_notes",
            "fields",
            "key_version",
            "entry_version",
            "metadata_sig",
            "deleted_at",
            "last_used_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.ListField(child=serializers.UUIDField()))
    def get_tags(self, entry):
        # Sorted so the client can rebuild the signed payload from the response
        # without re-sorting - and so two reads of one entry are byte-identical.
        return sorted(str(tag.uuid) for tag in entry.tags.all())


class _EntryAttributes(serializers.Serializer):
    """The signed attributes of an entry.

    key_version and entry_version are absent: both are the server's at
    creation and the row's on update. They are still inside the signature, so
    a client that signed anything else fails verification rather than writing
    a row it cannot re-verify.
    """

    type = serializers.ChoiceField(choices=EntryType.choices)
    folder = serializers.UUIDField(allow_null=True, required=False, default=None)
    tags = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=True, max_length=64, default=list
    )
    is_favorite = serializers.BooleanField()
    encrypted_name = _CiphertextField()
    encrypted_notes = _CiphertextField(allow_blank=True)
    fields = _FieldMapField()


class VaultEntryUpdateSerializer(_EntryAttributes, _SignedUpdate):
    pass


class VaultEntryCreateSerializer(_EntryAttributes, _SignedWrite):
    uuid = serializers.UUIDField()
    vault = serializers.UUIDField()


class TrashQuerySerializer(serializers.Serializer):
    """The trash a ``DELETE`` on the collection empties."""

    vault = serializers.UUIDField()


class ResignedEntrySerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    metadata_sig = _OpaqueField()


class ResignedEntriesSerializer(serializers.Serializer):
    """The entries a deletion changes, each signed as it will be stored:
    without its folder, or without the tags that go.

    Capped rather than paginated: a folder with 500 entries is a UI problem,
    and a silent truncation here would delete a folder while leaving entries
    in it.
    """

    entries = ResignedEntrySerializer(many=True, allow_empty=True, max_length=500)

    def validate_entries(self, entries):
        if len({entry["uuid"] for entry in entries}) != len(entries):
            raise serializers.ValidationError(_("The same entry is listed twice."))
        return entries


class StaleRowsSerializer(serializers.Serializer):
    """What one vault still holds under a superseded algorithm."""

    vault = serializers.UUIDField(source="uuid")
    has_stale_metadata = serializers.BooleanField(source="metadata")
    has_stale_wrap = serializers.BooleanField(source="wrap")
    folders = serializers.ListField(child=serializers.UUIDField())
    tags = serializers.ListField(child=serializers.UUIDField())
    entries = serializers.ListField(child=serializers.UUIDField())


MAX_ITEMS = 200
MAX_CIPHERTEXTS = 2000

ITEM_KEYS = {
    "metadata": {
        "kind",
        "encrypted_name",
        "encrypted_description",
        "metadata_sig",
        "expected_sig",
    },
    "wrap": {"kind", "wrapped_key", "hpke_suite", "wrapped_key_expected"},
    "folder": {"kind", "uuid", "encrypted_name", "metadata_sig", "expected_sig"},
    "tag": {"kind", "uuid", "encrypted_name", "metadata_sig", "expected_sig"},
    "entry": {
        "kind",
        "uuid",
        "encrypted_name",
        "encrypted_notes",
        "fields",
        "metadata_sig",
        "expected_sig",
    },
}


class MigrateItemSerializer(serializers.Serializer):
    """One rewrite. The key set is exact per kind: a plaintext column in the
    body is refused rather than ignored, so a migration can never carry a
    change the signature was not meant to cover."""

    kind = serializers.ChoiceField(choices=sorted(ITEM_KEYS))
    uuid = serializers.UUIDField(required=False)
    encrypted_name = _CiphertextField(required=False)
    encrypted_description = _CiphertextField(required=False, allow_blank=True)
    encrypted_notes = _CiphertextField(required=False, allow_blank=True)
    fields = _FieldMapField(required=False)
    metadata_sig = _OpaqueField(required=False)
    expected_sig = _OpaqueField(required=False)
    wrapped_key = _OpaqueField(required=False)
    wrapped_key_expected = _OpaqueField(required=False)
    hpke_suite = serializers.JSONField(required=False, validators=[validate_hpke_suite])

    def to_internal_value(self, data):
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("kind"), str)
            or data["kind"] not in ITEM_KEYS
        ):
            raise serializers.ValidationError(_("This kind of item is unknown."))
        if set(data) != ITEM_KEYS[data["kind"]]:
            raise serializers.ValidationError(
                _("These are not the keys an item of this kind takes.")
            )
        return super().to_internal_value(data)


class MigrateBatchSerializer(serializers.Serializer):
    items = serializers.ListField(
        child=MigrateItemSerializer(), min_length=1, max_length=MAX_ITEMS
    )

    def validate_items(self, items):
        seen = set()
        ciphertexts = 0
        for item in items:
            key = (item["kind"], item.get("uuid"))
            if key in seen:
                raise serializers.ValidationError(_("The same item is listed twice."))
            seen.add(key)
            ciphertexts += sum(
                1
                for name in (
                    "encrypted_name",
                    "encrypted_description",
                    "encrypted_notes",
                )
                if item.get(name)
            )
            ciphertexts += len(item.get("fields", {}))
        if ciphertexts > MAX_CIPHERTEXTS:
            raise serializers.ValidationError(
                _("This batch holds too many ciphertexts.")
            )
        return items
