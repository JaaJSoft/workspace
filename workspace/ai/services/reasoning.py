"""How long a model thinks before it answers, as OpenAI's ``reasoning_effort``."""

from django.db.models import TextChoices
from django.utils.translation import pgettext_lazy


class ReasoningEffort(TextChoices):
    """The levels a reply can be asked for, from the quickest to the slowest.

    Asking for none of them leaves it to the model.
    """

    NONE = "none", pgettext_lazy("reasoning effort", "None")
    LOW = "low", pgettext_lazy("reasoning effort", "Low")
    MEDIUM = "medium", pgettext_lazy("reasoning effort", "Medium")
    HIGH = "high", pgettext_lazy("reasoning effort", "High")
    XHIGH = "xhigh", pgettext_lazy("reasoning effort", "Very high")


# Tokens a level may reason for, on top of the reply's own cap: a backend
# counts both against the same one, and cuts the answer when it is spent.
REASONING_TOKENS = {
    ReasoningEffort.NONE: 0,
    ReasoningEffort.LOW: 4096,
    ReasoningEffort.MEDIUM: 8192,
    ReasoningEffort.HIGH: 16384,
    ReasoningEffort.XHIGH: 32768,
}
