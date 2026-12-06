"""How old a contact was on a given day, counted from their birthday."""

import calendar

from django.utils.translation import gettext, ngettext

# Below this, an age reads in months: a baby is "8 months", not "0 years".
MONTHS_UNTIL_YEARS = 24


def age_in_months(birthday, on):
    """The whole months someone born on *birthday* had lived on the day *on*,
    or None when either date is unknown or *on* comes before the birth.

    A month is complete on the day of the month the birth fell on, or on the
    last day of a month too short to have it: born on 31 January, one month
    old on 28 February; born on 29 February, one year old on 28 February.
    """
    if birthday is None or on is None or on < birthday:
        return None
    months = (on.year - birthday.year) * 12 + on.month - birthday.month
    last_day = calendar.monthrange(on.year, on.month)[1]
    if on.day < birthday.day and on.day != last_day:
        months -= 1
    return months


def age_label(months):
    """*months* of ``age_in_months`` as people say an age: "8 months",
    "3 years". The faces dialog of Photos says it the same way
    (``faceAgeLabel`` in faces.js)."""
    if months == 0:
        return gettext("Less than a month")
    if months < MONTHS_UNTIL_YEARS:
        return ngettext("%(count)s month", "%(count)s months", months) % {
            "count": months
        }
    years = months // 12
    return ngettext("%(count)s year", "%(count)s years", years) % {"count": years}
