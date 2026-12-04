"""Whether whoever opened an event stream would still be let in.

Access is checked when a stream opens, and a stream runs for half an hour.
What vouched for its user is asked again while it runs, read afresh.
"""

from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.utils.crypto import constant_time_compare
from knox.auth import TokenAuthentication
from rest_framework.authentication import BasicAuthentication

from workspace.users.services.api_tokens import token_stands


def access_stands(request):
    """Whether the user of *request* would be let in again, as it was
    authenticated.

    The account must still be active, and what the request showed must
    still hold:

    - a session must still exist and still be this user's, as Django judges
      it on each request: gone on a sign-out, void once the password changes;
    - an API token must not have been revoked, nor have expired;
    - a password must still be the one the account has.

    A request none of them vouched for stands on its account alone.

    Read only. ``django.contrib.auth.get_user`` flushes a session it refuses
    and re-keys one signed with a former secret, which is a request's to do,
    with a response to carry the new cookie.
    """
    user = get_user_model().objects.filter(pk=request.user.pk, is_active=True).first()
    if user is None:
        return False
    shown = getattr(request, "successful_authenticator", None)
    if isinstance(shown, TokenAuthentication):
        return token_stands(request.auth)
    if isinstance(shown, BasicAuthentication):
        # The hash the password was checked against when the stream opened.
        return constant_time_compare(user.password, request.user.password)
    session = getattr(request, "session", None)
    if session is None or not session.session_key:
        return True
    stored = type(session)(session.session_key)
    if stored.get(SESSION_KEY) != str(user.pk):
        return False
    signed = stored.get(HASH_SESSION_KEY)
    return bool(signed) and any(
        constant_time_compare(signed, valid)
        for valid in (
            user.get_session_auth_hash(),
            *user.get_session_auth_fallback_hash(),
        )
    )
