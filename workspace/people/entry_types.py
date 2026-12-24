"""What the type of an email, a phone or an address reads as."""

from django.utils.translation import pgettext_lazy

ENTRY_TYPE_LABELS = {
    "home": pgettext_lazy("contact detail type", "Home"),
    "work": pgettext_lazy("contact detail type", "Work"),
    "cell": pgettext_lazy("contact detail type", "Cell"),
    "fax": pgettext_lazy("contact detail type", "Fax"),
    "other": pgettext_lazy("contact detail type", "Other"),
}
