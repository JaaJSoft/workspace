"""Domain controller for WsgiDAV using Django's auth backend."""

from wsgidav.dav_error import DAVError
from wsgidav.dc.base_dc import BaseDomainController

from workspace.common.dav.auth import authenticate_basic
from workspace.common.password_attempts import TooManyAttempts


class DjangoBasicDomainController(BaseDomainController):
    """Authenticate WebDAV requests through ``common.dav.auth``.

    The Basic password may also be a Knox API token - the only credential
    OIDC-managed accounts (no usable local password) can present.
    """

    def __init__(self, wsgidav_app, config):
        super().__init__(wsgidav_app, config)

    def get_domain_realm(self, path_info, environ):
        return "Workspace"

    def require_authentication(self, realm, environ):
        return True

    def supports_http_digest_auth(self):
        return False

    def basic_auth_user(self, realm, user_name, password, environ):
        try:
            user = authenticate_basic(user_name, password, environ)
        except TooManyAttempts as refusal:
            raise DAVError(
                429,
                "Too many wrong passwords.",
                add_headers=[("Retry-After", str(refusal.retry_after))],
            ) from None
        if user is None:
            return False
        environ["workspace.user"] = user
        return True
