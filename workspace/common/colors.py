"""The colors a user picks, as they are stored and put into a style."""

import regex

# Both anchors, for a RegexField searches; \Z, for $ lets a trailing newline
# through.
HEX_COLOR = regex.compile(r"^#[0-9a-fA-F]{6}\Z")
