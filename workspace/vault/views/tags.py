"""Tags, the flat half of a vault's structure.

Deleting one re-signs every entry that carries it: the tag set is inside each
carrier's signature. That is the batch. A tag no entry carries needs no
signature, and a plain DELETE takes it.
"""

from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.generics import GenericAPIView, ListAPIView
from rest_framework.response import Response

from workspace.common.views import BatchView

from ..filters import TagFilter
from ..models import VaultTag
from ..queries import accessible_tags_q
from ..serializers import (
    ResignedEntriesSerializer,
    VaultTagCreateSerializer,
    VaultTagSerializer,
    VaultTagUpdateSerializer,
)
from ..services.removals import delete_tags
from ..services.tags import create_tag, update_tag
from .context import (
    VaultApiMixin,
    named_vault,
    refusals,
    removal_refusals,
    require_identity,
    resigned_entries,
)


class _TagView(VaultApiMixin, GenericAPIView):
    queryset = VaultTag.objects.none()
    serializer_class = VaultTagSerializer
    lookup_field = "uuid"
    # Small by nature: the tags of the vaults one person opens.
    pagination_class = None

    def get_queryset(self):
        return VaultTag.objects.filter(accessible_tags_q(self.request.user)).order_by(
            "created_at", "uuid"
        )


@extend_schema(tags=["Vault"])
@extend_schema_view(get=extend_schema(summary="List tags"))
class TagListView(_TagView, ListAPIView):
    filterset_class = TagFilter

    @extend_schema(
        summary="Create a tag",
        request=VaultTagCreateSerializer,
        responses={201: VaultTagSerializer},
    )
    @sensitive_variables()
    def post(self, request):
        identity = require_identity(request.user)
        body = VaultTagCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        vault = named_vault(request.user, data["vault"])
        with refusals():
            tag = create_tag(identity, vault, data)
        return Response(self.get_serializer(tag).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Vault"])
class TagDetailView(_TagView):
    @extend_schema(summary="Read a tag")
    @sensitive_variables()
    def get(self, request, uuid):
        return Response(self.get_serializer(self.get_object()).data)

    @extend_schema(
        summary="Rename or recolour a tag",
        description=(
            "The fields that change, `expected_sig` (the signature the tag "
            "was read with) and `metadata_sig` (its signature as it will be "
            "stored). 409 when the tag changed since it was read."
        ),
        request=VaultTagUpdateSerializer,
        responses={200: VaultTagSerializer},
    )
    @sensitive_variables()
    def patch(self, request, uuid):
        tag = self.get_object()
        body = VaultTagUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        changes = dict(body.validated_data)
        signature = changes.pop("metadata_sig")
        expected = changes.pop("expected_sig")
        identity = require_identity(request.user)
        with refusals(self.get_object):
            update_tag(identity, tag, changes, signature, expected)
        return Response(self.get_serializer(tag).data)

    @extend_schema(
        summary="Delete a tag no entry carries",
        description=(
            "409 while an entry, trashed ones included, carries it: such a "
            "tag is deleted through the batch, which carries the entries "
            "re-signed."
        ),
        responses={204: None},
    )
    def delete(self, request, uuid):
        tag = self.get_object()
        identity = require_identity(request.user)
        with removal_refusals(_("Entries still carry this tag."), self.get_object):
            delete_tags(identity, [tag], {})
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    tags=["Vault"],
    summary="Delete tags, taking them off the entries that carry them",
    description=(
        "`data` carries every entry that holds one of the tags, trashed ones "
        "included, signed as it will be stored: without them. All of it "
        "lands, or none."
    ),
)
class TagBatchView(VaultApiMixin, BatchView):
    queryset = VaultTag.objects.none()
    serializer_class = VaultTagSerializer
    batch_name = "VaultTag"
    batch_actions = {"delete": ResignedEntriesSerializer}

    def get_queryset(self):
        return VaultTag.objects.filter(accessible_tags_q(self.request.user))

    @sensitive_variables()
    def perform_delete(self, rows, data):
        identity = require_identity(self.request.user)
        with removal_refusals(
            _("The entries sent are not those that carry these tags.")
        ):
            delete_tags(identity, rows, resigned_entries(data))
