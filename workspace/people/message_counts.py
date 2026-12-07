"""How many messages the user exchanged with each address, for the modules
that carry messages to say.

``people`` owns the registry; a contributor registers from its own
``AppConfig.ready()``, so the dependency points at ``people`` and never back.
A counter is called as ``counter(user, addresses)`` with lowercase addresses
and returns ``{address: count}`` for those it knows.
"""

import logging
from collections import Counter

logger = logging.getLogger(__name__)


class MessageCountRegistry:
    def __init__(self):
        self._counters = []

    def register(self, counter):
        if counter not in self._counters:
            self._counters.append(counter)

    def unregister(self, counter):
        if counter in self._counters:
            self._counters.remove(counter)

    def counts(self, user, addresses):
        """The counts of every contributor added up. One that raises counts
        nothing: a broken contributor must not take the contact list down."""
        total = Counter()
        if not addresses:
            return total
        for counter in self._counters:
            try:
                total.update(counter(user, addresses))
            except Exception:
                logger.exception("Message counter %r failed", counter)
        return total


message_count_registry = MessageCountRegistry()
