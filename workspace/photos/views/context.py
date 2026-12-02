"""What the views of the module start from: the album a request is about and
the gates on what the caller may do there, and what an instance may lack."""

from django.http import Http404
from django.utils.translation import gettext as _
from rest_framework.exceptions import PermissionDenied

from workspace.common.exceptions import Unavailable
from workspace.common.views import unknown_rows

from ..actions import album_action_allowed
from ..queries import get_album_role, reachable_album
from ..services.embedding.registry import embeddings_available
from ..services.face_preferences import faces_available
from ..services.location_map import map_available


def require_faces():
    if not faces_available():
        raise Unavailable(_("Face grouping is not available on this server."))


def require_map():
    if not map_available():
        raise Unavailable(_("The map is not available on this server."))


def require_embeddings():
    if not embeddings_available():
        raise Unavailable(_("Search by image is not available on this server."))


def named_rows(found, uuids):
    """The rows of *found* that *uuids* name, in the order asked.

    *found* holds those of the request's rows the caller may act on. One
    left out refuses the request and is named in the refusal, exactly like
    one that does not exist.
    """
    by_pk = {row.pk: row for row in found}
    missing = [uuid for uuid in uuids if uuid not in by_pk]
    if missing:
        raise unknown_rows(missing)
    return [by_pk[uuid] for uuid in uuids]


class AlbumContextMixin:
    """Resolve the album of the URL and the caller's role in it, once.

    An album the caller cannot open answers 404, like one that does not
    exist. ``album_action`` names the action of the album registry a write
    answers to: the same gate the album's menu reads, so a menu never offers
    what the endpoint refuses. A method needing another one calls
    ``require_action`` itself.
    """

    album_kwarg = "album_uuid"
    album_action = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        album = self.resolve_album(**kwargs)
        if album is None:
            raise Http404
        self.album = album
        self.role = get_album_role(request.user, album)
        action = self.album_action
        if isinstance(action, dict):
            action = action.get(request.method)
        if action is not None:
            self.require_action(action)

    def resolve_album(self, **kwargs):
        return reachable_album(self.request.user, kwargs[self.album_kwarg])

    def allows(self, action):
        return album_action_allowed(
            action, self.request.user, self.album, role=self.role
        )

    def require_action(self, action):
        if not self.allows(action):
            raise PermissionDenied

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "album": self.album}
