"""The API's header credential, run in the zone and language of its user.

``TimezoneMiddleware`` and ``LanguageMiddleware`` only see the session user:
DRF reads a token later, inside the view. This class activates the user's
zone and language the moment it authenticates one; the middlewares'
``finally`` deactivates both.

The account password is not one of the API's credentials: checking it costs a
full password hash, paid again on every call. Scripts use an API token.
"""

from django.utils import timezone, translation
from drf_spectacular.contrib.knox_auth_token import KnoxTokenScheme
from knox.auth import TokenAuthentication as KnoxTokenAuthentication

from workspace.users.services.settings import get_user_language, get_user_timezone


class TokenAuthentication(KnoxTokenAuthentication):
    def authenticate(self, request):
        found = super().authenticate(request)
        if found is not None:
            user = found[0]
            timezone.activate(get_user_timezone(user))
            translation.activate(get_user_language(user))
            # What LanguageMiddleware answers in Content-Language.
            request._request.LANGUAGE_CODE = translation.get_language()
        return found


# The schema extension matches its class by path, never a subclass.
class TokenAuthenticationScheme(KnoxTokenScheme):
    target_class = "workspace.users.authentication.TokenAuthentication"
