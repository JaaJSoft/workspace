"""Entries, their trash, and what a selection of them can be asked.

An entry, its tag set and its complete field set are written in one
transaction, because one signature covers all three. A write split in two
would leave a stored signature matching nothing, and the next client to open
the entry would read a legitimate half-write as tampering.

The trash is outside that signature: trashing, restoring and destroying an
entry travel unsigned, alone or as a batch.
"""

from django.db import transaction
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.generics import GenericAPIView, ListAPIView, get_object_or_404
from rest_framework.response import Response

from workspace.common.exceptions import Conflict
from workspace.common.views import AvailableActionsView, BatchView, rows_in_order

from ..actions import VaultActionRegistry
from ..filters import EntryFilter, TrashFilter
from ..models import VaultEntry, VaultRole
from ..queries import (
    accessible_entries_q,
    get_vault_role,
    reachable_vault,
    vault_roles,
)
from ..serializers import (
    TrashQuerySerializer,
    VaultEntryCreateSerializer,
    VaultEntrySerializer,
    VaultEntryUpdateSerializer,
)
from ..services import trash
from ..services.entries import (
    create_entry,
    entry_queryset,
    required_entry_actions,
    stored_entry_data,
    update_entry,
)
from ..types import schema_for
from .context import (
    VaultApiMixin,
    named_vault,
    owner_only,
    refusals,
    require_action,
    require_identity,
)


class _EntryView(VaultApiMixin, GenericAPIView):
    queryset = VaultEntry.objects.none()
    serializer_class = VaultEntrySerializer
    lookup_field = "uuid"

    def _reachable(self):
        """Every entry the caller can reach, in the trash or out of it."""
        return entry_queryset().filter(accessible_entries_q(self.request.user))

    def get_queryset(self):
        return self._reachable()

    def _answer(self, entry, **kwargs):
        # Read again with its tags and fields, wherever it is by now: trashed
        # since the write, it is still the entry that was written. Destroyed,
        # it answers like any entry that is not there.
        stored = get_object_or_404(self._reachable(), pk=entry.pk)
        return Response(self.get_serializer(stored).data, **kwargs)


@extend_schema(tags=["Vault"])
@extend_schema_view(
    get=extend_schema(
        summary="List entries",
        description=(
            "Those out of the trash, each with every field it holds: a row "
            "cannot be verified without them. Names are ciphertext, so the "
            "filters are the ones the server can read."
        ),
    )
)
class EntryListView(_EntryView, ListAPIView):
    filterset_class = EntryFilter

    def get_queryset(self):
        live = self._reachable().filter(deleted_at__isnull=True)
        return live.order_by("-created_at", "uuid")

    @extend_schema(
        summary="Create an entry with its fields and tags",
        request=VaultEntryCreateSerializer,
        responses={201: VaultEntrySerializer},
    )
    @sensitive_variables()
    def post(self, request):
        identity = require_identity(request.user)
        body = VaultEntryCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        vault = named_vault(request.user, data["vault"])
        with refusals():
            entry = create_entry(request.user, identity, vault, data)
        return self._answer(entry, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Vault"])
class EntryDetailView(_EntryView):
    @extend_schema(summary="Read an entry", description="In the trash or out of it.")
    @sensitive_variables()
    def get(self, request, uuid):
        return Response(self.get_serializer(self.get_object()).data)

    def _update(self, request, *, partial):
        entry = self.get_object()
        body = VaultEntryUpdateSerializer(data=request.data, partial=partial)
        body.is_valid(raise_exception=True)
        # A partial body is laid over what the entry stores, so both verbs
        # check and write the same thing: every signed attribute.
        data = stored_entry_data(entry) | body.validated_data
        role = get_vault_role(request.user, entry.vault)
        for action_id in required_entry_actions(entry, data):
            require_action(action_id, request.user, entry, role)
        identity = require_identity(request.user)
        with refusals(self.get_object):
            update_entry(request.user, identity, entry, data)
        return self._answer(entry)

    @extend_schema(
        summary="Replace an entry, its fields and its tags",
        request=VaultEntryUpdateSerializer,
        responses={200: VaultEntrySerializer},
    )
    @sensitive_variables()
    def put(self, request, uuid):
        return self._update(request, partial=False)

    @extend_schema(
        summary="Change an entry",
        description=(
            "The attributes that change, `expected_sig` (the signature the "
            "entry was read with) and `metadata_sig` (its signature as it will "
            "be stored). `tags` and `fields`, when sent, replace the whole set. "
            "409 when the entry changed since it was read."
        ),
        request=VaultEntryUpdateSerializer,
        responses={200: VaultEntrySerializer},
    )
    @sensitive_variables()
    def patch(self, request, uuid):
        return self._update(request, partial=True)

    @extend_schema(
        summary="Move an entry to the trash",
        description="409 when it is there already.",
        responses={204: None},
    )
    def delete(self, request, uuid):
        entry = self.get_object()
        role = get_vault_role(request.user, entry.vault)
        require_action("trash", request.user, entry, role)
        if not trash.trash([entry.pk]):
            # Trashed or destroyed since the lookup: the second answers like
            # an entry that was never there.
            self.get_object()
            raise Conflict(_("This entry is in the trash."))
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Vault"])
class EntryRestoreView(_EntryView):
    @extend_schema(
        summary="Restore an entry from the trash",
        description=(
            "An entry already out of it is answered like one just restored, "
            "so a request sent again after a lost answer is not an error."
        ),
        request=None,
        responses={200: VaultEntrySerializer},
    )
    @sensitive_variables()
    def post(self, request, uuid):
        entry = self.get_object()
        if entry.deleted_at is not None:
            role = get_vault_role(request.user, entry.vault)
            require_action("restore", request.user, entry, role)
            trash.restore([entry.pk])
        # Read again: restored here, by someone else, or destroyed meanwhile.
        return Response(self.get_serializer(self.get_object()).data)


@extend_schema(tags=["Vault"])
@extend_schema_view(
    get=extend_schema(
        summary="List the entries in the trash",
        description="The last one trashed first, unless `ordering` says otherwise.",
    )
)
class EntryTrashView(_EntryView, ListAPIView):
    filterset_class = TrashFilter

    def get_queryset(self):
        trashed = self._reachable().filter(deleted_at__isnull=False)
        return trashed.order_by("-deleted_at", "uuid")

    @extend_schema(
        summary="Empty the trash of a vault",
        description=(
            "Destroys every entry in the trash of the vault `vault` names "
            "when the request arrives, however many. Its owner only. A vault "
            "the caller cannot open has no trash to empty."
        ),
        parameters=[TrashQuerySerializer],
        responses={204: None},
    )
    def delete(self, request):
        query = TrashQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        vault = reachable_vault(request.user, query.validated_data["vault"])
        if vault is not None:
            # Before looking at the trash: "not the owner" must not turn into
            # a success because there was nothing to destroy.
            if get_vault_role(request.user, vault) != VaultRole.OWNER:
                raise owner_only()
            trashed = VaultEntry.objects.filter(vault=vault, deleted_at__isnull=False)
            with transaction.atomic():
                # The rows in the trash now, held: a restore waits for them.
                # Locked without the joined vault, which would stay locked
                # for as long as its trash takes to empty.
                held = list(trashed.select_for_update().values_list("pk", flat=True))
                # Those rows and no other. Deleting by the filter would also
                # take an entry trashed since, which nothing holds: restored
                # before the delete ran, it would be destroyed all the same.
                doomed = VaultEntry.objects.filter(
                    pk__in=held, deleted_at__isnull=False
                )
                try:
                    trash.destroy(doomed, len(held))
                except trash.TrashChanged:
                    raise Conflict(
                        _("An entry left the trash while it was being emptied.")
                    ) from None
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    tags=["Vault"],
    summary="Trash, restore or destroy a selection of entries",
    description=(
        "`trash` and `restore` answer the entries, and leave alone those "
        "already where they are sent, so a batch sent again after a lost "
        "answer finishes the job. `delete` destroys entries that are in the "
        "trash, for good, and is the vault owner's alone. Nothing changes "
        "when one of the entries refuses."
    ),
)
class EntryBatchView(_EntryView, BatchView):
    batch_name = "VaultEntry"
    batch_actions = {"trash": None, "restore": None, "delete": None}

    def get_rows(self, uuids):
        # The rows alone: no action here reads a field, and the listing's
        # queryset would pull every ciphertext of the selection to decide.
        reachable = VaultEntry.objects.filter(accessible_entries_q(self.request.user))
        return rows_in_order(reachable, uuids)

    def _require(self, action_id, rows):
        user = self.request.user
        # One query for every role, then checks in memory.
        roles = vault_roles(user, {row.vault_id for row in rows})
        for row in rows:
            require_action(action_id, user, row, roles.get(row.vault_id))

    def perform_trash(self, rows, data):
        live = [row for row in rows if row.deleted_at is None]
        self._require("trash", live)
        # One trashed meanwhile keeps the moment it first went there.
        trash.trash([row.pk for row in live])
        return rows_in_order(self.get_queryset(), [row.pk for row in rows])

    def perform_restore(self, rows, data):
        trashed = [row for row in rows if row.deleted_at is not None]
        self._require("restore", trashed)
        trash.restore([row.pk for row in trashed])
        return rows_in_order(self.get_queryset(), [row.pk for row in rows])

    def perform_delete(self, rows, data):
        uuids = [row.pk for row in rows]
        # Read again under a lock: a restore committing between the check
        # and the delete would otherwise be destroyed with the rest. Without
        # the joins of the listing, which would lock the vault row too.
        self._require(
            "delete_forever",
            list(VaultEntry.objects.filter(pk__in=uuids).select_for_update()),
        )
        try:
            trash.destroy(
                VaultEntry.objects.filter(pk__in=uuids, deleted_at__isnull=False),
                len(uuids),
            )
        except trash.TrashChanged:
            raise Conflict(_("This entry is not in the trash.")) from None


@extend_schema(tags=["Vault"], summary="Get the actions available on entries")
class EntryAvailableActionsView(VaultApiMixin, AvailableActionsView):
    def get_available_actions(self, uuids):
        user = self.request.user
        entries = list(
            VaultEntry.objects.filter(
                accessible_entries_q(user), uuid__in=uuids
            ).prefetch_related("fields")
        )
        # Every role in two queries, then pure in-memory evaluation: an
        # action that queried would cost one query per entry.
        roles = vault_roles(user, {entry.vault_id for entry in entries})
        return {
            entry.uuid: VaultActionRegistry.get_available_actions(
                user,
                entry,
                role=roles[entry.vault_id],
                trashed=entry.deleted_at is not None,
                schema=schema_for(entry.type, default=()),
                present_fields=frozenset(
                    field.field_id for field in entry.fields.all()
                ),
            )
            for entry in entries
            # A miss means a wrap was revoked between the two queries.
            if entry.vault_id in roles
        }
