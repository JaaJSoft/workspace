"""The colors a user picks, as they are stored and put into a style."""

import re

# Both anchors, for a RegexField searches; \Z, for $ lets a trailing newline
# through.
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}\Z")
