"""A storage bucket as people are shown it: the figures and the bar.

Every page that draws one (the Files sidebar, the storage analysis, the
dashboard, the settings) hands a ``StorageGauge`` to its template, drawn by
files/ui/partials/storage_bar.html and storage_figures.html.
"""

from dataclasses import dataclass

from django.template.defaultfilters import filesizeformat
from django.utils.translation import gettext

from .quota import effective_quota, personal_usage, trashed_usage, usage_percent
from .storage_alerts import THRESHOLDS, level_for


@dataclass(frozen=True)
class StorageGauge:
    """Bytes *used* against *quota* (``None`` when unlimited), *trashed* of
    them in the trash."""

    used: int
    trashed: int
    quota: int | None

    @property
    def percent(self):
        return usage_percent(self.used, self.quota)

    @property
    def kept_percent(self):
        return usage_percent(self.used - self.trashed, self.quota)

    @property
    def trashed_percent(self):
        """What the trash adds to the bar, which never goes past its end."""
        return None if self.quota is None else self.percent - self.kept_percent

    @property
    def level(self):
        """ "warning" from the first alert threshold, "critical" from the last,
        else ""."""
        reached = 0 if self.quota is None else level_for(self.used, self.quota)
        if not reached:
            return ""
        return "critical" if reached == THRESHOLDS[-1] else "warning"

    @property
    def figures(self):
        """The short text next to the bar."""
        if self.quota is None:
            return gettext("%(size)s used") % {"size": filesizeformat(self.used)}
        return f"{filesizeformat(self.used)} / {filesizeformat(self.quota)}"

    @property
    def summary(self):
        """The same in a sentence, with the part of the trash."""
        if self.quota is None and not self.trashed:
            return self.figures
        values = {
            "used": filesizeformat(self.used),
            "size": filesizeformat(self.used),
            "trash": filesizeformat(self.trashed),
            "quota": filesizeformat(self.quota or 0),
            "percent": self.percent,
        }
        if self.quota is None:
            return gettext("%(size)s used, %(trash)s of it in the trash") % values
        if self.trashed:
            return (
                gettext(
                    "%(used)s of %(quota)s used, %(trash)s of it in the trash "
                    "(%(percent)s%%)"
                )
                % values
            )
        return gettext("%(used)s of %(quota)s used (%(percent)s%%)") % values


def personal_gauge(user):
    """The gauge of *user*'s personal files."""
    return StorageGauge(
        used=personal_usage(user),
        trashed=trashed_usage(user),
        quota=effective_quota(user),
    )
