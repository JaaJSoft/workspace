"""Task comments: creation and notification fan-out."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from workspace.common.services.mentions import mentioned_users, newly_mentioned_users
from workspace.notifications.services.notifications import notify_stream
from workspace.users.services.settings import in_recipient_languages

from ..events import CommentCreated, CommentDeleted, CommentUpdated
from ..models import TaskComment, TaskEvent
from ..queries import project_users
from .announcements import announce
from .events import record_task_event
from .notification_levels import apply_levels
from .watchers import apply_watchers, auto_watch

User = get_user_model()


@transaction.atomic
def add_comment(task, author, body):
    """Create a comment with its event, auto-watch and notification fan-out.

    The single write path for comments: the API viewset and the AI tool
    both go through here so the COMMENTED event, the author's auto-watch
    and the recipient fan-out can never drift apart.
    """
    comment = TaskComment.objects.create(task=task, author=author, body=body)
    record_task_event(task, type=TaskEvent.Type.COMMENTED, actor=author)
    auto_watch(task, [author])
    notify_comment_added(task, author, comment.body)
    announce(CommentCreated, task.project, actor=author, uuid=comment.pk, task=task.pk)
    return comment


def can_change_comment(user, comment):
    """Whether *user* may edit or delete *comment*: its author alone can,
    whatever their role in the project."""
    return comment.author_id == user.pk


def edit_comment(comment, body, *, actor):
    """Replace the text of *comment*, and notify whoever it now mentions.

    The same text is not an edit: nothing is marked, nor announced.
    """
    if body == comment.body:
        return comment
    old_body = comment.body
    task = comment.task
    # One write with what it tells: kept without it, the text would make the
    # retry a no-op, and nobody would hear of the edit.
    with transaction.atomic():
        comment.body = body
        comment.edited_at = timezone.now()
        comment.save(update_fields=["body", "edited_at"])
        notify_comment_edited(task, actor, old_body, comment.body)
        announce(
            CommentUpdated, task.project, actor=actor, uuid=comment.pk, task=task.pk
        )
    return comment


def delete_comment(comment, *, actor=None):
    """Take *comment* out of its task. The row stays, marked deleted."""
    comment.deleted_at = timezone.now()
    comment.save(update_fields=["deleted_at"])
    task = comment.task
    announce(CommentDeleted, task.project, actor=actor, uuid=comment.pk, task=task.pk)


def _notify_mentioned(task, actor, mentioned):
    recipients, priority_map = apply_levels(task.project_id, mentioned)
    if not recipients:
        return
    for users in in_recipient_languages(recipients):
        notify_stream(
            recipient_ids=[u.pk for u in users],
            source=task,
            origin="projects",
            title=_('%(actor)s mentioned you in a comment on "%(task)s"')
            % {"actor": actor.username, "task": task.title},
            url=task.get_absolute_url(),
            actor=actor,
            default_priority="high",
            priority_map=priority_map,
        )


def notify_comment_added(task, actor, body):
    """Notify about a new comment (never the actor).

    Project members mentioned in *body* get a high-priority mention
    notification - a mention is personal, so a muted watch does not block
    it. The regular one goes to the implicit set (task creator, assignees,
    prior commenters) plus the task's watchers, minus muted users and
    anyone who lost project access.
    """
    users = project_users(task.project)
    mentioned = mentioned_users(users, body, actor)
    if mentioned:
        _notify_mentioned(task, actor, mentioned)
    mentioned_ids = {u.pk for u in mentioned}

    recipients = set(task.assignees.all())
    if task.created_by:
        recipients.add(task.created_by)
    commenter_ids = (
        task.comments.filter(deleted_at__isnull=True)
        .exclude(author=actor)
        .values_list("author", flat=True)
        .distinct()
    )
    recipients.update(User.objects.filter(pk__in=commenter_ids))
    allowed_by_id = {u.pk: u for u in users if u.is_active}
    recipients = apply_watchers(task, recipients, allowed_by_id)
    # After the watcher union: an actor or mentioned user watching the
    # task would otherwise be re-added to the regular set.
    recipients = [
        u for u in recipients if u.pk != actor.pk and u.pk not in mentioned_ids
    ]
    recipients, priority_map = apply_levels(task.project_id, recipients)
    for users in in_recipient_languages(recipients):
        notify_stream(
            recipient_ids=[u.pk for u in users],
            source=task,
            origin="projects",
            title=_('%(actor)s commented on "%(task)s"')
            % {"actor": actor.username, "task": task.title},
            url=task.get_absolute_url(),
            actor=actor,
            priority_map=priority_map,
        )


def notify_comment_edited(task, actor, old_body, new_body):
    """Notify only project members newly mentioned by the edit."""
    newly_mentioned = newly_mentioned_users(
        project_users(task.project), actor, old_body, new_body
    )
    if newly_mentioned:
        _notify_mentioned(task, actor, newly_mentioned)
