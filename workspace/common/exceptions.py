"""API errors DRF has no class for."""

from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.exceptions import APIException


class Conflict(APIException):
    """The request is valid and the current state refuses it: a name already
    taken, a sprint already running. Fixing the request changes nothing; the
    state has to change first."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = _("The current state does not allow this.")
    default_code = "conflict"


class BadGateway(APIException):
    """A server this one had to reach for the request failed or refused: the
    mail server down, a folder it will not rename. Nothing in the request is
    wrong, and the same request may pass later."""

    status_code = status.HTTP_502_BAD_GATEWAY
    default_detail = _("A server this request depends on did not answer.")
    default_code = "bad_gateway"


class RemoteRefused(APIException):
    """A connection the request creates or changes was refused by the remote
    it names, or the server will not call its address: nothing was saved."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = _("The remote server refused the connection.")
    default_code = "remote_refused"


class Gone(APIException):
    """The row existed and is gone for good: a public link past its expiry,
    an undo asked for after its window closed. The same request will never
    pass, which is what tells it from a 404."""

    status_code = status.HTTP_410_GONE
    default_detail = _("This is no longer available.")
    default_code = "gone"


class Unavailable(APIException):
    """The server lacks what the request needs and nothing in the request can
    change that: no AI provider, no face grouping, no map tiles."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = _("This server does not offer this.")
    default_code = "unavailable"
