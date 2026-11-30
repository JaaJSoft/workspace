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
