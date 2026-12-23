"""Events whose rule is no longer walked become the plain events they now are.

A rule that recurs by the hour or below, that names too much, or that carries
an EXRULE is not a series any more. A row still marked as one would show no
occurrence at all.

What is refused is copied from the calendar's services rather than imported: a
migration keeps its meaning when they change.
"""

from math import prod

from django.db import migrations
from icalendar.parser import Contentline
from icalendar.prop import vRecur

TIMES_OF_DAY = ("BYHOUR", "BYMINUTE", "BYSECOND")
PARTS = {
    "FREQ",
    "INTERVAL",
    "COUNT",
    "UNTIL",
    "WKST",
    "BYDAY",
    "BYMONTH",
    "BYMONTHDAY",
    "BYYEARDAY",
    "BYWEEKNO",
    "BYSETPOS",
    *TIMES_OF_DAY,
}


def body_is_walked(body):
    parts = dict(vRecur.from_ical(body))
    freq = parts.get("FREQ")
    return (
        freq in (["DAILY"], ["WEEKLY"], ["MONTHLY"], ["YEARLY"])
        and not set(parts) - PARTS
        and prod(len(parts.get(part, [None])) for part in TIMES_OF_DAY) <= 24
        and sum(map(len, parts.values())) <= 100
        and len(parts.get("BYSETPOS", ())) <= 10
        and not (freq == ["DAILY"] and "BYSETPOS" in parts)
    )


def is_walked(rule):
    bodies = []
    try:
        for line in filter(None, map(str.strip, rule.splitlines())):
            line = line if ":" in line else f"RRULE:{line}"
            name, _params, value = Contentline(line).parts()
            if name.upper() == "RRULE":
                bodies.append(value)
            elif name.upper() not in ("RDATE", "EXDATE"):
                return False
        return len(bodies) <= 5 and all(map(body_is_walked, bodies))
    except ValueError, TypeError:
        return False


def forwards(apps, schema_editor):
    Event = apps.get_model("calendar", "Event")
    db = schema_editor.connection.alias
    series = Event.objects.using(db).filter(is_recurring=True)
    refused = [
        pk
        for pk, rule in series.values_list("pk", "recurrence_rule").iterator()
        if not is_walked(rule)
    ]
    series.filter(pk__in=refused).update(is_recurring=False, recurrence_until=None)


class Migration(migrations.Migration):
    dependencies = [
        ("calendar", "0026_eventmember_reply_pending_since"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
