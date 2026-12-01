from workspace.core.sse_registry import MailboxSSEProvider

from .services.progress import JOB_PROGRESSED, SLUG


class ImportsSSEProvider(MailboxSSEProvider):
    slug = SLUG
    events = frozenset({JOB_PROGRESSED})
