"""The API's header credentials, run in the zone and language of their user.

``TimezoneMiddleware`` and ``LanguageMiddleware`` only see the session user:
DRF reads a token or a password later, inside the view. These classes
activate the user's zone and language the moment they authenticate one; the
middlewares' ``finally`` deactivates both.
"""

from django.utils import timezone, translation
from drf_spectacular.authentication import BasicScheme
from drf_spectacular.contrib.knox_auth_token import KnoxTokenScheme
from knox.auth import TokenAuthentication as KnoxTokenAuthentication
from rest_framework.authentication import (
    BasicAuthentication as DrfBasicAuthentication,
)

from workspace.users.services.settings import get_user_language, get_user_timezone


class _UserLocale:
    def authenticate(self, request):
        found = super().authenticate(request)
        if found is not None:
            user = found[0]
            timezone.activate(get_user_timezone(user))
            translation.activate(get_user_language(user))
            # What LanguageMiddleware answers in Content-Language.
            request._request.LANGUAGE_CODE = translation.get_language()
        return found


class TokenAuthentication(_UserLocale, KnoxTokenAuthentication):
    pass


class BasicAuthentication(_UserLocale, DrfBasicAuthentication):
    pass


# The schema extensions match their class by path, never a subclass.
class TokenAuthenticationScheme(KnoxTokenScheme):
    target_class = "workspace.users.authentication.TokenAuthentication"


class BasicAuthenticationScheme(BasicScheme):
    target_class = "workspace.users.authentication.BasicAuthentication"
