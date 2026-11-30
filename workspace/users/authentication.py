"""The API's header credentials, run in the zone of the user they name.

``TimezoneMiddleware`` only sees the session user: DRF reads a token or a
password later, inside the view. These classes activate the user's zone the
moment they authenticate one; the middleware's ``finally`` deactivates it.
"""

from django.utils import timezone
from drf_spectacular.authentication import BasicScheme
from drf_spectacular.contrib.knox_auth_token import KnoxTokenScheme
from knox.auth import TokenAuthentication as KnoxTokenAuthentication
from rest_framework.authentication import (
    BasicAuthentication as DrfBasicAuthentication,
)

from workspace.users.services.settings import get_user_timezone


class _UserZone:
    def authenticate(self, request):
        found = super().authenticate(request)
        if found is not None:
            timezone.activate(get_user_timezone(found[0]))
        return found


class TokenAuthentication(_UserZone, KnoxTokenAuthentication):
    pass


class BasicAuthentication(_UserZone, DrfBasicAuthentication):
    pass


# The schema extensions match their class by path, never a subclass.
class TokenAuthenticationScheme(KnoxTokenScheme):
    target_class = "workspace.users.authentication.TokenAuthentication"


class BasicAuthenticationScheme(BasicScheme):
    target_class = "workspace.users.authentication.BasicAuthentication"
