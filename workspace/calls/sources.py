"""What a call belongs to, as the module that owns it answers for it.

``calls`` imports none of these modules: each registers its source from its
``AppConfig.ready()``.
"""


class CallSource:
    # ``source_type`` of its calls.
    slug: str

    def rows(self, user):
        """The rows whose call *user* may be in, as a queryset of their model."""
        raise NotImplementedError

    def audience(self, uuid):
        """Ids of the users who may be in the call of the row *uuid*: ``rows``
        seen from the other side."""
        raise NotImplementedError

    def names(self, uuids, user):
        """``{uuid: name}`` of these rows, as *user* reads them."""
        raise NotImplementedError

    def url(self, uuid):
        """The page of the row in the web app."""
        raise NotImplementedError

    def started(self, call, actor):
        """*actor* is the first one in. Part of the transaction that says so."""

    def ended(self, call, seconds):
        """The last one left, *seconds* after the first came in. Part of the
        transaction that says so."""


class CallSourceRegistry:
    def __init__(self):
        self._sources = {}

    def register(self, source):
        self._sources[source.slug] = source

    def get(self, slug):
        return self._sources.get(slug)

    def all(self):
        return list(self._sources.values())


call_source_registry = CallSourceRegistry()
