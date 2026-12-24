"""How the API reads a request body."""

import io
import json
import re

from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser

# The escape of one half of a surrogate pair. Written as bytes, a lone half is
# invalid UTF-8 already: only the escape reaches the parsed value.
_SURROGATE_ESCAPE = re.compile(rb"\\u[dD][89a-fA-F]")


class StrictJSONParser(JSONParser):
    """DRF's parser, refusing what the standard library reads and no answer
    can carry.

    Half a surrogate pair is a Python string no UTF-8 response can hold: once
    stored in a free-form field, every list showing the row answers 500. A
    body nested past the stack raises ``RecursionError``, no ``ValueError``.
    """

    def parse(self, stream, media_type=None, parser_context=None):
        body = stream.read()
        try:
            data = super().parse(io.BytesIO(body), media_type, parser_context)
            if _SURROGATE_ESCAPE.search(body):
                json.dumps(data, ensure_ascii=False).encode()
        except RecursionError:
            raise ParseError("JSON parse error - nested too deep") from None
        except UnicodeEncodeError:
            raise ParseError("JSON parse error - unpaired surrogate") from None
        return data
