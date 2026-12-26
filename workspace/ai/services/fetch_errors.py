"""What a fetch from another server raises when it did not get its answer."""

import httpx2


class FetchError(ValueError):
    """A server that did not give what was asked of it.

    *transient* when the same fetch may succeed later: the server timed out,
    was unreachable, rate-limited the request or failed on its side. Any
    other status is the server's final answer for that request.
    """

    def __init__(self, message, *, transient):
        super().__init__(message)
        self.transient = transient


def is_transient(exc: Exception) -> bool:
    """Whether the request that raised *exc* may succeed if made again."""
    if isinstance(exc, httpx2.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return isinstance(exc, httpx2.TransportError)
