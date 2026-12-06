"""The order the contact list is shown in, a ``people`` user setting.

Declared in ``people/user_settings.py``, where the API refuses a malformed
value; the reader still falls back to the default on one.
"""

from django.utils.translation import gettext_lazy as _

from workspace.users.services.settings import get_setting

MODULE = "people"
SORT = "sort"

BY_NAME = "name"
RECENTLY_ADDED = "recently_added"
MOST_CONTACTED = "most_contacted"
SORT_CHOICES = (
    (BY_NAME, _("Name")),
    (RECENTLY_ADDED, _("Recently added")),
    (MOST_CONTACTED, _("Most contacted")),
)
SORTS = tuple(value for value, _label in SORT_CHOICES)


def preferred_sort(user):
    value = get_setting(user, MODULE, SORT, default=BY_NAME)
    return value if value in SORTS else BY_NAME
