"""The editing lock of a file: who is writing it, and until when.

Taking or handing back the lock fences writers out, so it takes a right to
write, as a WebDAV or a WOPI lock does. Reading it does not.
"""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import File
from ..queries import FilePermission
from ..serializers import FileLocked, FileLockSerializer, locked_payload
from ..services import locks
from .context import NodeMixin

LOCK_TTL = timedelta(minutes=5)

_HELD = OpenApiResponse(
    description="Someone else holds the lock: `locked_by` says who."
)


@extend_schema(tags=["Files"])
class FileLockView(NodeMixin, APIView):
    needs = {"PUT": FilePermission.WRITE, "DELETE": FilePermission.WRITE}

    def _current(self):
        return File.objects.select_related("locked_by").get(pk=self.node.pk)

    @extend_schema(
        summary="Get the lock of a file",
        description="Every field null while nobody holds it.",
        responses={200: FileLockSerializer},
    )
    def get(self, request, uuid):
        return Response(FileLockSerializer(self.node).data)

    @extend_schema(
        summary="Take the lock of a file, or keep it",
        description=(
            "Held for five minutes from the request: an editor asks again "
            "while it is open. Taking a free lock and keeping one's own "
            "answer alike."
        ),
        request=None,
        responses={200: FileLockSerializer, 423: _HELD},
    )
    def put(self, request, uuid):
        now = timezone.now()
        deadline = now + LOCK_TTL
        # Only the caller's app lock (no token) is renewed: a WOPI or DAV lock
        # of theirs keeps the deadline its protocol set.
        taken = locks.keep(
            self.node, request.user, Q(lock_token=""), lock_expires_at=deadline
        ) or locks.acquire(
            self.node,
            request.user,
            Q(locked_by__isnull=True) | Q(lock_expires_at__lte=now),
            locked_at=now,
            lock_expires_at=deadline,
            # An app lock carries no token. Clearing the previous holder's is
            # what stops their WOPI or DAV client from refreshing this one.
            lock_token="",
        )
        current = self._current()
        if not taken and not (
            current.locked_by_id == request.user.pk and current.is_locked()
        ):
            raise FileLocked(locked_payload(current.locked_by))
        return Response(FileLockSerializer(current).data)

    @extend_schema(
        summary="Hand the lock of a file back",
        description="One's own, or one already free or past its deadline.",
        responses={204: None, 423: _HELD},
    )
    def delete(self, request, uuid):
        # Someone else's live lock stays: handing it back for them and taking
        # it next would walk around the 423.
        mine_or_past = Q(locked_by=request.user) | Q(
            lock_expires_at__lte=timezone.now()
        )
        if not locks.release(self.node, mine_or_past, actor=request.user):
            holder = self._current().locked_by
            if holder is not None:
                raise FileLocked(locked_payload(holder))
        return Response(status=status.HTTP_204_NO_CONTENT)
