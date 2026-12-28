"""What the line a conversation keeps of a call says."""

from django.utils.translation import gettext


def format_duration(seconds):
    """Human label for a call duration, in the active language.

    No em-dash; uses 'min' / 'h'.
    """
    if seconds < 60:
        # Translators: a call duration under a minute, "45s".
        return gettext("%(seconds)ss") % {"seconds": seconds}
    if seconds < 3600:
        # Translators: a call duration under an hour, "12 min".
        return gettext("%(minutes)s min") % {"minutes": seconds // 60}
    # Translators: a call duration of an hour or more, "1 h 05".
    return gettext("%(hours)s h %(minutes)s") % {
        "hours": seconds // 3600,
        "minutes": f"{(seconds % 3600) // 60:02d}",
    }


def call_duration_label(facts):
    """How long the call lasted, or "" for one that runs or whose length
    nobody knows."""
    seconds = facts.get("duration_seconds")
    return "" if seconds is None else format_duration(seconds)


def system_call_label(facts):
    """The whole line, in the active language."""
    if facts.get("state") != "ended":
        return gettext("Call started")
    if duration := call_duration_label(facts):
        return gettext("Call ended - %(duration)s") % {"duration": duration}
    return gettext("Call ended")
