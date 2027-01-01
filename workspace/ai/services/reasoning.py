"""How long a model thinks before it answers, as OpenAI's ``reasoning_effort``."""

from django.db.models import TextChoices
from django.utils.translation import pgettext_lazy

from workspace.users.services.settings import get_setting

# The choice of leaving it to the model, next to the levels.
AUTO = "auto"


class ReasoningEffort(TextChoices):
    """The levels a reply can be asked for, from the quickest to the slowest.

    Asking for none of them (``AUTO``) leaves it to the model.
    """

    NONE = "none", pgettext_lazy("reasoning effort", "None")
    LOW = "low", pgettext_lazy("reasoning effort", "Low")
    MEDIUM = "medium", pgettext_lazy("reasoning effort", "Medium")
    HIGH = "high", pgettext_lazy("reasoning effort", "High")
    XHIGH = "xhigh", pgettext_lazy("reasoning effort", "Very high")


# What somebody who never picked a level gets.
DEFAULT_EFFORT = ReasoningEffort.MEDIUM

# Tokens a level may reason for, on top of the reply's own cap: a backend
# counts both against the same one, and cuts the answer when it is spent.
REASONING_TOKENS = {
    ReasoningEffort.NONE: 0,
    ReasoningEffort.LOW: 4096,
    ReasoningEffort.MEDIUM: 8192,
    ReasoningEffort.HIGH: 16384,
    ReasoningEffort.XHIGH: 32768,
}


def effort_for(user, asked=None) -> str | None:
    """The level what an assistant writes for *user* is asked for.

    *asked* is what the request said, ``AUTO`` included; without it, the
    choice *user* keeps in Chat holds, whether or not they are there to see
    the message written. None leaves it to the model.
    """
    chosen = asked
    if not chosen:
        preferences = get_setting(user, "chat", "preferences")
        if isinstance(preferences, dict):
            chosen = preferences.get("reasoningEffort")
    if chosen == AUTO:
        return None
    return chosen if chosen in ReasoningEffort.values else DEFAULT_EFFORT.value
