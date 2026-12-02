"""The vault collection and its members.

Nothing is stored unsigned: the server rebuilds the metadata it is about to
write, re-encodes it canonically and checks the caller's signature over it,
which is the only part of the trust chain it can hold.
"""

from django.db.models import Count, Prefetch, Q
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.generics import GenericAPIView, ListAPIView, get_object_or_404
from rest_framework.response import Response

from workspace.common.views import AvailableActionsView

from ..actions import VaultTargetActionRegistry
from ..models import Vault, VaultKeyWrap
from ..queries import get_vault_role, user_vault_ids, vault_roles
from ..serializers import VaultCreateSerializer, VaultSerializer, VaultUpdateSerializer
from ..services.vaults import (
    create_vault,
    delete_vault,
    update_vault,
    vault_update_actions,
)
from .context import VaultApiMixin, owner_only, refusals, require_identity


def _vaults(user):
    """The vaults *user* can open, with what the serializer reads."""
    return (
        Vault.objects.filter(uuid__in=user_vault_ids(user))
        .select_related("owner__vault_identity")
        .prefetch_related(
            Prefetch(
                "key_wraps",
                queryset=VaultKeyWrap.objects.filter(recipient=user),
                to_attr="own_wraps",
            )
        )
        # Annotated, not counted per row. The trash is left out because the
        # number answers "how much is in this vault", and a trashed entry is
        # on its way out of it.
        .annotate(
            entry_count=Count("entries", filter=Q(entries__deleted_at__isnull=True))
        )
    )


class _VaultView(VaultApiMixin, GenericAPIView):
    queryset = Vault.objects.none()
    serializer_class = VaultSerializer
    lookup_field = "uuid"
    # Small by nature: the vaults one person opens.
    pagination_class = None

    def get_queryset(self):
        return _vaults(self.request.user)

    def _answer(self, vault, **kwargs):
        # Read again for what the listing annotates. Deleted since the write,
        # it answers like any vault that is not there.
        stored = get_object_or_404(self.get_queryset(), pk=vault.pk)
        return Response(self.get_serializer(stored).data, **kwargs)


@extend_schema(tags=["Vault"])
@extend_schema_view(get=extend_schema(summary="List the vaults the caller can open"))
class VaultListView(_VaultView, ListAPIView):
    @extend_schema(
        summary="Create a vault",
        description=(
            "The uuid is the client's: the vault key is sealed to it before "
            "the request exists. 409 when a row already holds it, which is "
            "also what a request sent again after a lost answer gets."
        ),
        request=VaultCreateSerializer,
        responses={201: VaultSerializer},
    )
    @sensitive_variables()
    def post(self, request):
        identity = require_identity(request.user)
        body = VaultCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        with refusals():
            vault = create_vault(request.user, identity, body.validated_data)
        return self._answer(vault, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Vault"])
class VaultDetailView(_VaultView):
    def _require(self, vault, action_ids):
        """Refuse unless the registry offers the caller every action of
        *action_ids* on *vault*."""
        role = get_vault_role(self.request.user, vault)
        if not all(
            VaultTargetActionRegistry.is_action_available(
                action_id, self.request.user, vault, role=role
            )
            for action_id in action_ids
        ):
            raise owner_only()

    @extend_schema(summary="Read a vault")
    @sensitive_variables()
    def get(self, request, uuid):
        return Response(self.get_serializer(self.get_object()).data)

    @extend_schema(
        summary="Rename, restyle or mark a vault",
        description=(
            "The fields that change, `expected_sig` (the signature the vault "
            "was read with) and `metadata_sig` (its signature as it will be "
            "stored). 409 when the vault changed since it was read."
        ),
        request=VaultUpdateSerializer,
        responses={200: VaultSerializer},
    )
    @sensitive_variables()
    def patch(self, request, uuid):
        vault = self.get_object()
        # Before the body is read: someone offered no change at all on this
        # vault is refused the same way for a body that is malformed and for
        # one that is not. Which change it asks for is judged once it is read.
        role = get_vault_role(request.user, vault)
        if not VaultTargetActionRegistry.get_available_actions(
            request.user, vault, role=role
        ):
            raise owner_only()
        body = VaultUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        changes = dict(body.validated_data)
        signature = changes.pop("metadata_sig")
        expected = changes.pop("expected_sig")
        self._require(vault, vault_update_actions(vault, changes))
        identity = require_identity(request.user)
        with refusals(self.get_object):
            update_vault(identity, vault, changes, signature, expected)
        return self._answer(vault)

    @extend_schema(
        summary="Delete a vault",
        description="With everything it holds. Nothing brings it back.",
        responses={204: None},
    )
    def delete(self, request, uuid):
        vault = self.get_object()
        self._require(vault, ["delete"])
        if not delete_vault(vault):
            # Gone since the lookup: answered like any vault that is not there.
            self.get_object()
            raise NotFound
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Vault"], summary="Get the actions available on vaults")
class VaultAvailableActionsView(VaultApiMixin, AvailableActionsView):
    def get_available_actions(self, uuids):
        user = self.request.user
        # Every role in two queries, then pure in-memory evaluation.
        roles = vault_roles(user, uuids)
        return {
            vault.uuid: VaultTargetActionRegistry.get_available_actions(
                user, vault, role=roles[vault.uuid]
            )
            for vault in Vault.objects.filter(uuid__in=roles)
        }
