"""Keeping secrets out of logs and error reports.

Distinct from :func:`workspace.common.logging.scrub`, which strips CR/LF to
stop log injection and hides nothing. This module hides values: a field whose
*name* marks it as a secret never reaches a log record, a traceback or an
error report, whatever code path put it there.

The catalogue matches names, not values, because the values are opaque
base64url by construction - there is nothing in a wrapped private key that
distinguishes it from a thumbnail path.

Scope: every logger that reaches the project's console handler, plus anything
an error reporter renders. Access logs are not covered - `django.server` keeps
Django's own handler and does not propagate, and in production the access log
belongs to gunicorn, outside Django's logging entirely. Nothing here puts a
secret in a URL, so no value crosses that line today; a feature that did would
need the handler taught about this filter as well.
"""

import logging
from collections.abc import Mapping

import regex
from django.views.debug import SafeExceptionReporterFilter

REDACTED = "[redacted]"

# password / secret_key / session_key anywhere in the name; wrapped_,
# previous_wrapped_, expected_wrapped_ and encrypted_ as a prefix only, token
# and _encrypted as a suffix only - so `designation`, the `prompt_tokens`
# counters and a PDF's `encrypted` flag stay
# legible, while access_token, refresh_token and oauth2_data_encrypted do not.
# Signatures and public keys (`sig_public`, `metadata_sig`) are public by
# design: the server hands them to every account that verifies them.
_SENSITIVE_NAME = regex.compile(
    r"(password|secret_key|session_key|^wrapped_|^previous_wrapped_"
    r"|^expected_wrapped_|^encrypted_|token$|_encrypted$)",
    regex.IGNORECASE,
)

# Names that talk about a secret without holding one: whether a share link has
# a password, whether the visitor proved it, the timestamp a Celery claim
# compares against. Redacting them only blinds the log line that explains why
# an access was refused.
_DESCRIBES_A_SECRET = regex.compile(
    r"(^(has|is|needs|requires)_|_(ok|verified)$|^claim_token$)",
    regex.IGNORECASE,
)

# The name of a name=value in a message, whether already formatted or still a
# format string. It is looked for from its first letter only: tried from each
# letter of a long run of them, the scan would be quadratic.
_ASSIGNED_NAME = regex.compile(
    r"(?<![A-Za-z0-9_])[0-9]*(?P<name>[A-Za-z_][A-Za-z0-9_]*)="
)

# The value of a secret. It reads on past an & or a |: a password may hold one,
# and stopping there would leave the rest of it in the log.
_SECRET_VALUE = regex.compile(r"[^\s,;]+")

# A printf conversion, its width and precision left to the arguments included.
_CONVERSION = regex.compile(r"%(?:\([A-Za-z0-9_]+\))?[-+ #0-9.*]*[a-zA-Z%]")


def is_sensitive_name(name) -> bool:
    """True if a field called *name* must never appear in a log or a report."""
    name = str(name)
    return bool(_SENSITIVE_NAME.search(name)) and not _DESCRIBES_A_SECRET.search(name)


def redact(value):
    """Redact *value*, walking into mappings and sequences by key name.

    Every Mapping, not only dict: logging accepts any of them as a record's
    named arguments, and a read-only or custom one is still a mapping whose
    keys name secrets. A plain dict comes back - the redacted copy has no
    reason to keep the original's type, and some cannot be rebuilt anyway.

    A sequence holding nothing sensitive comes back as the very object that
    went in: a tuple subclass takes one positional argument per field, so
    rebuilding it from an iterable raises - and a filter that raises inside a
    handler kills the logging call itself.
    """
    if isinstance(value, Mapping):
        return {
            key: REDACTED if is_sensitive_name(key) else redact(inner)
            for key, inner in value.items()
        }
    if isinstance(value, (list, tuple)):
        rebuilt = [redact(item) for item in value]
        if all(new is old for new, old in zip(rebuilt, value, strict=True)):
            return value
        return rebuilt if isinstance(value, list) else tuple(rebuilt)
    return value


def _secret_spans(message):
    """Where each secret spelled out in *message* starts and ends.

    Only the value of a secret is read: reading an ordinary one would skip the
    assignment it holds, the password of ``status=ok&password=hunter2``.
    """
    end = 0
    for match in _ASSIGNED_NAME.finditer(message):
        if match.start() < end or not is_sensitive_name(match["name"]):
            continue
        if value := _SECRET_VALUE.match(message, match.end()):
            end = value.end()
            yield value.span()


class SecretRedactingFilter(logging.Filter):
    """Strip secrets from a record before any handler formats it.

    Two shapes are covered: a secret carried in a logging argument, and a
    secret already spelled out in the message as ``name=value``. Both come
    from the same well-meant line - "log the request body so we can debug
    this" - and neither is visible in review once it is there.

    A secret passed positionally cannot be matched to the name in front of its
    placeholder, so a format string that names one has every positional
    argument redacted. Blunt, and the only direction that fails closed.
    """

    def filter(self, record):
        # Both passes below are full regex scans of the message, and an
        # assignment is what they look for - one substring test spares that
        # cost to the records that hold none, which is nearly all of them.
        scannable = isinstance(record.msg, str) and "=" in record.msg
        if isinstance(record.args, Mapping):
            record.args = redact(record.args)
        elif isinstance(record.args, tuple):
            if scannable and self._names_a_secret_positionally(record.msg):
                # Redacted into the message, not into the arguments: a
                # "[redacted]" handed to a %d makes getMessage() raise, and
                # logging then drops the record instead of writing a blunt one.
                record.msg = self._blank_conversions(record.msg)
                record.args = ()
            else:
                record.args = tuple(redact(arg) for arg in record.args)
        if scannable:
            record.msg = self._redact_assignments(record.msg)
        return True

    @staticmethod
    def _blank_conversions(message):
        """Every conversion replaced by the substitute, ``%%`` by the percent
        it would have rendered as - the message is its own final form once the
        arguments are gone."""
        return _CONVERSION.sub(
            lambda match: "%" if match.group(0) == "%%" else REDACTED, message
        )

    @staticmethod
    def _names_a_secret_positionally(message):
        # Any percent, not only a conversion read whole: one may hold a space
        # ("% s"), where the value ends.
        return any("%" in message[start:end] for start, end in _secret_spans(message))

    @staticmethod
    def _redact_assignments(message):
        """A placeholder goes with the value it is part of. Its argument is no
        longer there when it was positional, and a mapping may hold more keys
        than the message asks for."""
        kept, position = [], 0
        for start, end in _secret_spans(message):
            kept += message[position:start], REDACTED
            position = end
        return "".join(kept) + message[position:]


class RedactingExceptionReporterFilter(SafeExceptionReporterFilter):
    """Extend Django's own catalogue with this project's field names.

    A traceback is where a secret escapes even when no line ever logged it,
    because every frame's local variables are rendered. Django already hides
    ``password``-ish names; the wrapped keys and the ciphertexts are ours to
    declare.
    """

    def is_active(self, request):
        # Django's own filter stands down under DEBUG, on the reasoning that a
        # developer wants the whole frame. A DEBUG deployment is precisely the
        # accident where the technical 500 page reaches someone it should not,
        # so this one never stands down.
        return True

    def get_traceback_frame_variables(self, request, tb_frame):
        # Django cleanses a frame's locals only where @sensitive_variables
        # named them, which leaves every undecorated frame rendering whatever
        # it happens to hold. Matching on the name catches the rest; a view
        # holding key material under an innocent name still has to declare it.
        return [
            (name, self.cleansed_substitute if is_sensitive_name(name) else value)
            for name, value in super().get_traceback_frame_variables(request, tb_frame)
        ]

    def get_post_parameters(self, request):
        parameters = super().get_post_parameters(request)
        return {
            key: REDACTED if is_sensitive_name(key) else value
            for key, value in parameters.items()
        }

    def cleanse_setting(self, key, value):
        if is_sensitive_name(key):
            return self.cleansed_substitute
        return super().cleanse_setting(key, value)
