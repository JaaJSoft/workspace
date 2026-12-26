"""The lines a conversation keeps of what happened to it: a call, a member
coming or going, a new name.

A line is a message of kind ``SYSTEM`` whose ``tool_data`` holds the facts.
Its words are made when it is shown, in the reader's language: the row is
stored once for every member.
"""

from django.utils.translation import gettext, ngettext

from .call_labels import system_call_label

CALL = "call"
MEMBER_ADDED = "member_added"
MEMBER_REMOVED = "member_removed"
MEMBER_LEFT = "member_left"
ROLE_CHANGED = "member_role_changed"
RENAMED = "renamed"


def named(user):
    """*user* as a line keeps them: who it was, under the name of that day."""
    if user is None:
        return None
    return {"id": user.pk, "name": user.get_full_name() or user.username}


def _name(person):
    return (person or {}).get("name") or ""


def _added(facts):
    users, actor = facts.get("users") or [], _name(facts.get("by"))
    if len(users) != 1:
        return ngettext(
            "%(count)s person joined the group",
            "%(count)s people joined the group",
            len(users),
        ) % {"count": len(users)}
    if actor:
        return gettext("%(actor)s added %(user)s") % {
            "actor": actor,
            "user": _name(users[0]),
        }
    return gettext("%(user)s joined the group") % {"user": _name(users[0])}


def _removed(facts):
    users, actor = facts.get("users") or [], _name(facts.get("by"))
    if len(users) != 1:
        return ngettext(
            "%(count)s person is no longer in the group",
            "%(count)s people are no longer in the group",
            len(users),
        ) % {"count": len(users)}
    if actor:
        return gettext("%(actor)s removed %(user)s") % {
            "actor": actor,
            "user": _name(users[0]),
        }
    return gettext("%(user)s is no longer in the group") % {"user": _name(users[0])}


def _left(facts):
    return gettext("%(user)s left the group") % {"user": _name(facts.get("user"))}


def _role_changed(facts):
    member, by = facts.get("user") or {}, facts.get("by") or {}
    names = {"actor": _name(by), "user": _name(member)}
    # Someone changing their own role, or the group handing itself to its
    # oldest member, has nobody else to name.
    by_someone_else = bool(by) and by.get("id") != member.get("id")
    if facts.get("role") == "admin":
        if by_someone_else:
            return gettext("%(actor)s made %(user)s an admin") % names
        return gettext("%(user)s is now an admin") % names
    if by_someone_else:
        return gettext("%(actor)s removed the admin role from %(user)s") % names
    return gettext("%(user)s is no longer an admin") % names


def _renamed(facts):
    return gettext("%(actor)s renamed the group to %(title)s") % {
        "actor": _name(facts.get("by")),
        "title": facts.get("title") or "",
    }


_LABELS = {
    CALL: system_call_label,
    MEMBER_ADDED: _added,
    MEMBER_REMOVED: _removed,
    MEMBER_LEFT: _left,
    ROLE_CHANGED: _role_changed,
    RENAMED: _renamed,
}


def system_message_label(tool_data):
    """What a line says, in the active language. Empty for facts of a kind
    this version does not know."""
    if not isinstance(tool_data, dict):
        return ""
    label = _LABELS.get(tool_data.get("type"))
    return label(tool_data) if label else ""
