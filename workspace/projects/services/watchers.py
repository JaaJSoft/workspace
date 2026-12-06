"""Task watch state: explicit subscriptions, mutes, and their fan-out.

A ``TaskWatcher`` row is the user's explicit stance on one task: watching
(``muted=False``) adds them to every recipient set the implicit rules would
build, muted (``muted=True``) removes them from it. No row means the
implicit rules alone decide. Mentions and assignment notifications are
personal and bypass the muted state; the per-project/module notification
levels still apply on top (``notification_levels``).
"""

from collections import defaultdict

from django.utils.translation import gettext

from workspace.notifications.services.notifications import notify_stream
from workspace.users.services.settings import in_recipient_languages

from ..events import TaskUpdated
from ..models import TaskStatus, TaskWatcher
from ..queries import project_users
from .announcements import announce
from .notification_levels import apply_levels


def set_watch_state(task, user, *, muted):
    """Upsert the user's explicit watch state on *task*."""
    watcher, created = TaskWatcher.objects.get_or_create(
        task=task, user=user, defaults={"muted": muted}
    )
    changed = created
    if not created and watcher.muted != muted:
        watcher.muted = muted
        watcher.save(update_fields=["muted"])
        changed = True
    if changed:
        _announce_watchers(task, user)
    return watcher


def clear_watch_state(task, user):
    """Drop the explicit state; the implicit rules decide again."""
    cleared, _ = TaskWatcher.objects.filter(task=task, user=user).delete()
    if cleared:
        _announce_watchers(task, user)


def _announce_watchers(task, user):
    # Who watches a task shows on it.
    announce(TaskUpdated, task.project, actor=user, uuid=task.pk)


def auto_watch(task, users):
    """Subscribe *users* who opted into auto-watch (on comment/assignment)."""
    auto_watch_tasks({task: users})


def auto_watch_tasks(users_by_task):
    """``auto_watch`` over {task: users} in one insert.

    An existing row is left as it is: a muted one stays muted, since
    auto-watch may never override an explicit opt-out.
    """
    from workspace.users.services.settings import get_setting

    opted_in = {}
    rows = []
    for task, users in users_by_task.items():
        for user in users:
            if user.pk not in opted_in:
                opted_in[user.pk] = get_setting(
                    user, "projects", "auto_watch", default=True
                )
            if opted_in[user.pk]:
                rows.append(TaskWatcher(task=task, user=user))
    if rows:
        TaskWatcher.objects.bulk_create(rows, ignore_conflicts=True)


def watch_states(tasks):
    """Watch rows for *tasks* -> {task_id: {user_id: muted}}."""
    states = defaultdict(dict)
    rows = TaskWatcher.objects.filter(task__in=tasks).values_list(
        "task_id", "user_id", "muted"
    )
    for task_id, user_id, muted in rows:
        states[task_id][user_id] = muted
    return states


def apply_watchers(task, recipients, allowed_by_id):
    """Union non-muted watchers into *recipients* and drop muted users.

    *allowed_by_id* maps user id -> User for everyone currently allowed to
    receive the task's notifications (project access, active); watchers who
    lost access since subscribing are skipped at send time.
    """
    states = watch_states([task]).get(task.pk, {})
    kept = {
        u.pk: u
        for u in recipients
        if u.pk in allowed_by_id and states.get(u.pk) is not True
    }
    for uid, muted in states.items():
        if not muted and uid in allowed_by_id:
            kept.setdefault(uid, allowed_by_id[uid])
    return list(kept.values())


def notify_status_changed(moved, actor):
    """Notify each moved task's non-muted watchers - never the actor.

    *moved* is ``[(task, old_status)]`` within one project. Watchers are the
    whole audience here: status changes have no implicit recipient set, so
    only an explicit subscription opts into them. Keyed on the task with its
    own stream, so a task dragged across several columns merges into one
    unread row instead of stacking.
    """
    if not moved:
        return
    project = moved[0][0].project
    allowed = {u.pk: u for u in project_users(project) if u.is_active}
    states = watch_states([task for task, _ in moved])
    watchers = {
        task: [
            uid
            for uid, muted in states.get(task.pk, {}).items()
            if not muted and uid in allowed and (actor is None or uid != actor.pk)
        ]
        for task, _old_status in moved
    }
    audience = dict.fromkeys(uid for uids in watchers.values() for uid in uids)
    if not audience:
        return
    recipients, priority_map = apply_levels(
        project.pk, [allowed[uid] for uid in audience]
    )
    for users in in_recipient_languages(recipients):
        reading = {u.pk for u in users}
        for task, uids in watchers.items():
            recipient_ids = [uid for uid in uids if uid in reading]
            if not recipient_ids:
                continue
            notify_stream(
                recipient_ids=recipient_ids,
                source=task,
                origin="projects",
                title=_status_change_title(task, actor),
                url=task.get_absolute_url(),
                actor=actor,
                priority_map=priority_map,
                stream="status",
            )


def _status_change_title(task, actor):
    """The notification title, in the language active for its recipients."""
    who = actor.username if actor else gettext("Someone")
    if task.status.category == TaskStatus.Category.DONE:
        return gettext('%(actor)s completed "%(task)s"') % {
            "actor": who,
            "task": task.title,
        }
    return gettext('%(actor)s moved "%(task)s" to %(status)s') % {
        "actor": who,
        "task": task.title,
        "status": task.status.name,
    }
