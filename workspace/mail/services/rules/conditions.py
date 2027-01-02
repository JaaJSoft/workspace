"""Condition tree evaluator.

Pure functions: take a parsed condition node (from ``schema.py``) and a
``MailMessage`` row, return ``bool``. The evaluator never writes to the DB
and never touches IMAP - it is safe to run inside any transaction.
"""

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import regex

from workspace.common.html_text import html_to_text

from .patterns import pattern_within_bounds
from .schema import (
    BOOL_FIELDS,
    DATE_FIELDS,
    TEXT_FIELDS,
    GroupCondition,
    LeafCondition,
)

logger = logging.getLogger(__name__)


class OwnerZones:
    """The timezone a date typed without an offset is read in: the account
    owner's, looked up once per owner however many messages are evaluated."""

    def __init__(self):
        self._zones = {}

    def of(self, message):
        from workspace.users.services.settings import get_user_timezone

        owner_id = message.account.owner_id
        if owner_id not in self._zones:
            self._zones[owner_id] = get_user_timezone(message.account.owner)
        return self._zones[owner_id]


# Bounded timeout so a pathological regex cannot stall the IMAP sync.
REGEX_TIMEOUT_SECONDS = 1.0


def _addr_strings(addr_list: Iterable[Any]) -> list:
    """Flatten a list of ``{name, email}`` dicts to the strings the operator
    should search through (both name and email considered)."""
    out = []
    for entry in addr_list or []:
        if isinstance(entry, dict):
            if entry.get("email"):
                out.append(entry["email"])
            if entry.get("name"):
                out.append(entry["name"])
        elif entry:
            out.append(str(entry))
    return out


def _text_field_values(message, field: str) -> list:
    """Return the list of strings to search for a given text field."""
    if field == "from":
        return [s for s in (message.from_email, message.from_name) if s]
    if field == "to":
        return _addr_strings(message.to_addresses)
    if field == "cc":
        return _addr_strings(message.cc_addresses)
    if field == "recipient":
        return _addr_strings(message.to_addresses) + _addr_strings(message.cc_addresses)
    if field == "subject":
        return [message.subject or ""]
    if field == "body":
        text = message.body_text or ""
        if not text and message.body_html:
            # A message synced before its HTML part was read for a text body.
            text = html_to_text(message.body_html)
        return [text]
    if field == "folder":
        return [message.folder.name if message.folder_id else ""]
    return []


def _bool_field_value(message, field: str) -> bool:
    if field == "has_attachments":
        return bool(message.has_attachments)
    if field == "is_starred":
        return bool(message.is_starred)
    return False


def _date_field_value(message, field: str) -> datetime | None:
    if field == "date":
        return message.date
    return None


def _normalize(s: str, case_sensitive: bool) -> str:
    return s if case_sensitive else (s or "").lower()


def _matches_pattern(values: list, pattern: str, case_sensitive: bool) -> bool:
    # The case is the engine's to ignore: a pattern put in lower case says
    # something else, \S becoming \s.
    flags = 0 if case_sensitive else regex.IGNORECASE
    if not pattern_within_bounds(pattern, flags):
        # A rule stored before the bounds existed: the compilation it would
        # ask for is the cost the bounds exist for, so it matches nothing.
        logger.warning("regex pattern over the compile bounds, matching nothing")
        return False
    try:
        return any(
            regex.search(pattern, value, flags=flags, timeout=REGEX_TIMEOUT_SECONDS)
            for value in values
        )
    except Exception:
        # Besides a timeout and a pattern it refuses, the engine has bugs of its
        # own that a pattern can reach (a TypeError, a RecursionError). None of
        # them may take the rule's other conditions along.
        logger.warning("regex eval failed (timeout or bad pattern)")
        return False


def _eval_text(values: list, op: str, value: Any, case_sensitive: bool) -> bool:
    if op != "equals" and isinstance(value, str) and not value.strip():
        # A rule stored before blank values were refused: every text contains
        # the empty string, nearly every one a space, and the rule would act
        # on messages nobody meant.
        return False
    if op == "matches_regex":
        return _matches_pattern(values, value, case_sensitive)
    if op == "in_list":
        needles = [_normalize(v, case_sensitive) for v in value]
        haystacks = [_normalize(v, case_sensitive) for v in values]
        return any(n == h for n in needles for h in haystacks)

    needle = _normalize(value, case_sensitive) if isinstance(value, str) else value
    for raw in values:
        hay = _normalize(raw, case_sensitive)
        if op == "contains" and needle in hay:
            return True
        if op == "equals" and needle == hay:
            return True
        if op == "starts_with" and hay.startswith(needle):
            return True
        if op == "ends_with" and hay.endswith(needle):
            return True
    return False


def _eval_leaf(node: LeafCondition, message, zones: OwnerZones) -> bool:
    if node.field in TEXT_FIELDS:
        return _eval_text(
            _text_field_values(message, node.field),
            node.op,
            node.value,
            node.case_sensitive,
        )
    if node.field in BOOL_FIELDS:
        actual = _bool_field_value(message, node.field)
        if node.op == "is_true":
            return actual is True
        if node.op == "is_false":
            return actual is False
        return False
    if node.field in DATE_FIELDS:
        actual = _date_field_value(message, node.field)
        if actual is None or not isinstance(node.value, str):
            return False
        try:
            target = datetime.fromisoformat(node.value)
        except ValueError:
            return False
        if target.tzinfo is None:
            # "2026-01-01" typed in the rules dialog is the rule owner's
            # midnight; left naive it cannot even be compared to the date.
            target = target.replace(tzinfo=zones.of(message))
        if node.op == "greater_than":
            return actual > target
        if node.op == "less_than":
            return actual < target
    return False


def evaluate_node(
    node: LeafCondition | GroupCondition, message, zones: OwnerZones | None = None
) -> bool:
    """Evaluate a parsed condition node against a ``MailMessage`` row.

    Empty groups: ``all`` of nothing is ``True`` (vacuously true), ``any``
    of nothing is ``False`` (no witness). Standard logic identities.

    A caller evaluating many messages passes one `OwnerZones` for them all.
    """
    zones = zones or OwnerZones()
    if isinstance(node, LeafCondition):
        return _eval_leaf(node, message, zones)
    if not node.conditions:
        return node.type == "all"
    results = (evaluate_node(c, message, zones) for c in node.conditions)
    if node.type == "all":
        return all(results)
    return any(results)
