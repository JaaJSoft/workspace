"""File comment audience and notification fan-out."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from workspace.common.services.mentions import mentioned_users, newly_mentioned_users
from workspace.notifications.services.notifications import notify_stream
from workspace.users.services.settings import in_recipient_languages

from ..models import FileComment

User = get_user_model()


def mentionable_users(file_obj):
    """Users who can see *file_obj*: owner, group members, share targets.

    Mirrors the access branches of ``files.queries`` (owned / group folder /
    shared with a user / shared with a group / shared with a project); keep
    the two in sync. Sorted by username for stable autocomplete lists.
    """
    from workspace.projects.queries import project_users

    users = {}
    # A group node's owner sees it through the group, like any member: once
    # they leave it, owning the node grants nothing.
    if file_obj.owner.is_active and file_obj.group_id is None:
        users[file_obj.owner_id] = file_obj.owner
    group_ids = set(
        file_obj.shares.filter(shared_with_group__isnull=False).values_list(
            "shared_with_group_id", flat=True
        )
    )
    if file_obj.group_id:
        group_ids.add(file_obj.group_id)
    if group_ids:
        for user in User.objects.filter(groups__in=group_ids, is_active=True):
            users.setdefault(user.pk, user)
    for share in file_obj.shares.filter(shared_with__is_active=True).select_related(
        "shared_with"
    ):
        users.setdefault(share.shared_with_id, share.shared_with)
    for share in file_obj.shares.filter(
        shared_with_project__isnull=False
    ).select_related("shared_with_project"):
        for user in project_users(share.shared_with_project):
            if user.is_active:
                users.setdefault(user.pk, user)
    return sorted(users.values(), key=lambda u: u.username.lower())


def _file_url(file_obj):
    return f"/files/{file_obj.parent_id}" if file_obj.parent_id else "/files"


def _notify_mentioned(file_obj, actor, mentioned):
    with transaction.atomic():
        for users in in_recipient_languages(mentioned):
            notify_stream(
                recipient_ids=[u.pk for u in users],
                source=file_obj,
                origin="files",
                title=_('%(actor)s mentioned you in a comment on "%(name)s"')
                % {"actor": actor.username, "name": file_obj.name},
                url=_file_url(file_obj),
                actor=actor,
                default_priority="high",
            )


def notify_comment_added(file_obj, actor, body, *, audience=None):
    """Notify about a new comment.

    Audience members mentioned in *body* get a high-priority mention
    notification; the owner and prior commenters get the regular one, as
    long as they can still open the file.
    """
    if audience is None:
        audience = mentionable_users(file_obj)
    mentioned = mentioned_users(audience, body, actor)
    if mentioned:
        _notify_mentioned(file_obj, actor, mentioned)
    mentioned_ids = {u.pk for u in mentioned}

    recipient_ids = {file_obj.owner_id}
    recipient_ids.update(
        FileComment.objects.filter(file=file_obj, deleted_at__isnull=True).values_list(
            "author", flat=True
        )
    )
    recipient_ids -= mentioned_ids | {actor.pk}
    recipients = [user for user in audience if user.pk in recipient_ids]
    with transaction.atomic():
        for users in in_recipient_languages(recipients):
            notify_stream(
                recipient_ids=[u.pk for u in users],
                source=file_obj,
                origin="files",
                title=_('%(actor)s commented on "%(name)s"')
                % {"actor": actor.username, "name": file_obj.name},
                url=_file_url(file_obj),
                actor=actor,
            )


def edit_comment(comment, body, *, actor, audience=None):
    """Replace the text of *comment*, and notify whoever it now mentions.

    The same text is not an edit: nothing is marked, nor notified.
    """
    if body == comment.body:
        return comment
    old_body = comment.body
    # One write with what it tells: kept without it, the text would make the
    # retry a no-op, and nobody would hear of the mention.
    with transaction.atomic():
        comment.body = body
        comment.edited_at = timezone.now()
        comment.save(update_fields=["body", "edited_at"])
        notify_comment_edited(comment.file, actor, old_body, body, audience=audience)
    return comment


def notify_comment_edited(file_obj, actor, old_body, new_body, *, audience=None):
    """Notify only audience members newly mentioned by the edit."""
    if audience is None:
        audience = mentionable_users(file_obj)
    newly_mentioned = newly_mentioned_users(audience, actor, old_body, new_body)
    if newly_mentioned:
        _notify_mentioned(file_obj, actor, newly_mentioned)
