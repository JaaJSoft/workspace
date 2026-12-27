"""Another writer's change landing in the middle of a request."""

from unittest import mock


def written_meanwhile(serializer_class, write):
    """Patch *serializer_class* so *write* lands once the view has loaded the
    row - what another writer committing during the request looks like."""
    real_is_valid = serializer_class.is_valid

    def is_valid(serializer, *args, **kwargs):
        write()
        return real_is_valid(serializer, *args, **kwargs)

    return mock.patch.object(serializer_class, "is_valid", is_valid)
