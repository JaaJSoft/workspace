"""A limit on how many wrong passwords one account may be tried with.

What counts is a password not tried yet: a phone that keeps sending the one it
was set up with is not guessing, and must not shut out the laptop next to it.
"""

import hashlib
import ipaddress
import json
import logging

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest
from rest_framework.settings import api_settings

from workspace.common.logging import scrub

from .client_address import client_address

logger = logging.getLogger(__name__)

WINDOW = 15 * 60  # seconds, from the first wrong password
FROM_ONE_NETWORK = 10
FROM_ANYWHERE = 100
# How long the owner's own networks stay out of the wider limit, which would
# otherwise let anyone keep them signed out.
KNOWN_FOR = 30 * 24 * 60 * 60


class TooManyAttempts(Exception):
    """Too many wrong passwords were tried on the account to check another."""

    retry_after = WINDOW


class PasswordAttempts:
    """The attempts on *username* through *entry*, counted apart from its others.

    *meta* is the WSGI environ of the request, or its ``request.META``. An
    unknown username is counted like any other, so a refusal says nothing about
    which accounts exist.
    """

    def __init__(self, entry, username, meta):
        self._label = f"{entry}: {username}"
        network = client_network(meta)
        self._anywhere = _key(entry, username)
        self._here = network and _key(entry, username, network)
        self._known = network and _key("known", username, network)

    def check(self):
        """Raise ``TooManyAttempts`` once the limit is reached.

        To call before the password is checked, and through ``succeeded`` again
        after: guesses sent all at once are all let in before the first of them
        is counted.
        """
        keys = [key for key in (self._here, self._anywhere, self._known) if key]
        counts = cache.get_many(keys)
        if counts.get(self._here, 0) >= FROM_ONE_NETWORK:
            raise TooManyAttempts
        if counts.get(self._anywhere, 0) >= FROM_ANYWHERE and not (
            counts.get(self._known)
        ):
            raise TooManyAttempts

    def failed(self, password):
        tried = _fingerprint(password)
        for key, most in (
            (self._here, FROM_ONE_NETWORK),
            (self._anywhere, FROM_ANYWHERE),
        ):
            if key and cache.add(f"{key}:{tried}", True, WINDOW):
                if _count(key) == most:
                    logger.warning(
                        "Too many wrong passwords, %s refused for a while",
                        scrub(self._label),
                    )

    def succeeded(self):
        self.check()
        if self._here:
            cache.delete(self._here)
            cache.set(self._known, True, KNOWN_FOR)


def _count(key):
    cache.add(key, 0, WINDOW)
    try:
        return cache.incr(key)
    except ValueError:  # it expired in between
        return 0


def _key(*parts):
    digest = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
    return f"password_attempts:{digest}"


def _fingerprint(password):
    """Enough of a slow hash to tell two wrong passwords apart, and no more."""
    return hashlib.scrypt(
        password.encode("utf-8", "replace"),
        salt=settings.SECRET_KEY.encode(),
        n=2**10,
        r=8,
        p=1,
        dklen=4,
    ).hex()


def client_network(meta):
    """The network a request comes from, or None when nothing tells it.

    Behind a proxy no ``NUM_PROXIES`` declares, everyone has the proxy's
    address: a limit on it would let any visitor shut the account's owner out.
    A client that writes the header itself gains the wider limit, no more.
    An IPv6 client holds a whole /64 and may take a new address in it at will.
    """
    if api_settings.NUM_PROXIES is None and "HTTP_X_FORWARDED_FOR" in meta:
        return None
    request = HttpRequest()
    request.META = meta
    address = client_address(request)
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address or None
    if ip.version == 4 or ip.ipv4_mapped:
        return str(ip)
    return str(ipaddress.IPv6Network((int(ip), 64), strict=False))
