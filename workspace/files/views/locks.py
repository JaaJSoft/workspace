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
from ..sse_provider import push_file_event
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
        mine = File.objects.filter(pk=self.node.pk)
        # Each condition sits in the UPDATE itself, not in the row read
        # earlier: the lock can change hands in between, and of two requests
        # that both read it as free only one may win.
        # Only the caller's app lock (no token) is renewed: a WOPI or DAV lock
        # of theirs keeps the deadline its protocol set.
        taken = mine.filter(locked_by=request.user, lock_token="").update(
            lock_expires_at=deadline
        ) or (
            # An app lock carries no token. Clearing the previous holder's is
            # what stops their WOPI or DAV client from refreshing this one.
            mine.filter(Q(locked_by__isnull=True) | Q(lock_expires_at__lte=now)).update(
                locked_by=request.user,
                locked_at=now,
                lock_expires_at=deadline,
                lock_token="",
            )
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
        freed = (
            File.objects.filter(pk=self.node.pk)
            .filter(
                Q(locked_by=request.user)
                | Q(locked_by__isnull=True)
                | Q(lock_expires_at__lte=timezone.now())
            )
            .update(locked_by=None, locked_at=None, lock_expires_at=None, lock_token="")
        )
        if not freed:
            raise FileLocked(locked_payload(self._current().locked_by))
        push_file_event(
            self.node,
            "lock_released",
            request.user.username,
            exclude_user_id=request.user.pk,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
