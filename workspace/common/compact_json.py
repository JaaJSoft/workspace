"""JSON written for a machine to read: a stream, a log, a push message."""

import json

from django.core.serializers.json import DjangoJSONEncoder


def dump_compact(value):
    """*value* as JSON text without whitespace, accents left unescaped: a push
    message has 4 KB to hold everything.

    Dates, UUIDs and decimals are written as strings. A NaN or an infinity
    raises, since no browser reads one back.
    """
    return json.dumps(
        value,
        cls=DjangoJSONEncoder,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
