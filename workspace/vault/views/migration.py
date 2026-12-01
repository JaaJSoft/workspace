"""Moving stored rows from a superseded algorithm to the current suite.

The server holds no key, so it can never re-seal anything: it lists what a
caller still has under a superseded id, and checks the rewrites the browser
sends back. The listing is a shortcut, never a guarantee - a server that omits
rows only leaves them where they are, which refusing the writes would do too.
"""

from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict

from ..queries import reachable_vault
from ..serializers import MigrateBatchSerializer, StaleRowsSerializer
from ..services import migration
from ..services.census import stale_rows
from ..throttling import MigrateUserThrottle
from .context import VaultApiMixin, require_identity


@extend_schema(tags=["Vault"])
class MigrationListView(VaultApiMixin, APIView):
    @extend_schema(
        summary="List what the caller still holds under a superseded algorithm",
        description=(
            "One row per vault with something to rewrite, trashed entries "
            "included. Not paginated: a vault is one row."
        ),
        responses=StaleRowsSerializer(many=True),
    )
    def get(self, request):
        return Response(StaleRowsSerializer(stale_rows(request.user), many=True).data)


@extend_schema(tags=["Vault"])
class VaultMigrateView(VaultApiMixin, APIView):
    throttle_classes = [MigrateUserThrottle]

    @extend_schema(
        summary="Rewrite rows under the current suite, all or nothing",
        description=(
            "Each item carries the ciphertexts of one row sealed again, its "
            "new signature, and the one it was read with: 409 when a row "
            "changed since."
        ),
        request=MigrateBatchSerializer,
        responses={204: None},
    )
    @sensitive_variables()
    def post(self, request, uuid):
        vault = reachable_vault(request.user, uuid)
        if vault is None:
            raise NotFound
        identity = require_identity(request.user)
        serializer = MigrateBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            migration.apply_batch(
                request.user, identity, vault, serializer.validated_data["items"]
            )
        except migration.RowOutOfReach:
            # One answer for a row that does not exist, one of another vault
            # and one that is not the caller's to rewrite.
            raise ValidationError(
                {"items": [_("An item names a row that is not in this vault.")]}
            ) from None
        except migration.Conflict:
            raise Conflict(_("A row changed since it was read.")) from None
        except migration.Refused as refusal:
            raise ValidationError({"detail": refusal.detail}) from None
        return Response(status=status.HTTP_204_NO_CONTENT)
