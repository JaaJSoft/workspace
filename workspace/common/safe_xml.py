"""XML from someone else, parsed without the means to do harm.

No format read here needs a DTD, and it is the door to entity expansion: a
document that declares one is refused. The parser says so rather than a scan of
the bytes, which another encoding or a quoted ``<!DOCTYPE`` gets wrong.
"""

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring


class XmlRefused(ValueError):
    """A document that cannot be parsed."""


class DtdRefused(XmlRefused):
    """A document that declares a DTD."""


def parse_xml(data):
    """The root element of *data*. Raises :class:`XmlRefused`."""
    try:
        return fromstring(data, forbid_dtd=True)
    except DefusedXmlException as exc:
        raise DtdRefused("The document declares a DTD.") from exc
    except (ParseError, LookupError, ValueError) as exc:
        # LookupError and ValueError: an encoding the document names and expat
        # cannot read.
        raise XmlRefused("The document is not well-formed XML.") from exc
