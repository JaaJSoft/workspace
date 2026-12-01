from workspace.core.sse_registry import MailboxSSEProvider

from .services.progress import JOB, SLUG


class ImportsSSEProvider(MailboxSSEProvider):
    slug = SLUG
    events = frozenset({JOB})
