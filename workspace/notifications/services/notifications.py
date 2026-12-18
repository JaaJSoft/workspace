from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from workspace.common.cache import cached, invalidate_tags
from workspace.core.events import emit
from workspace.core.module_registry import registry
from workspace.core.sse_registry import notify_sse

from ..events import (
    NotificationCreated,
    NotificationDeleted,
    NotificationRead,
    NotificationUnread,
    NotificationUpdated,
)
from ..models import Notification
from ..tasks import send_push_notification

_UNREAD_TTL = 300  # 5 minutes
_PRIORITY_RANK = {"low": 0, "normal": 1, "high": 2, "urgent": 3}


def _user_tag(user_id):
    return f"notif:user:{user_id}"


# Model label -> Notification FK field. Most FK targets are the containers
# users open (conversation, not message) and double as dedup key and
# auto-read trigger; a mail message is the exception, since the message
# itself is the unit the user opens.
SOURCE_FIELDS = {
    "chat.conversation": "conversation",
    "files.file": "file",
    "projects.task": "task",
    "calendar.event": "event",
    "calendar.poll": "poll",
    "mail.mailmessage": "mail_message",
    "photos.album": "album",
}


def source_field(source):
    """FK field name on Notification for *source*; ValueError if unmapped."""
    label = source._meta.label_lower
    try:
        return SOURCE_FIELDS[label]
    except KeyError:
        raise ValueError(
            f"{label} is not a notification source; add it to SOURCE_FIELDS"
        ) from None


def _resolve_module_icon(origin, icon):
    """Fill the icon from the module registry when not explicitly provided."""
    module = registry.get(origin)
    if module and not icon:
        icon = module.icon
    return icon


def _announce(user_ids):
    """Refresh the unread caches of *user_ids* and wake their streams.

    Both wait for the commit: a client woken by the stream, or any request
    reading the count, before the rows are visible would cache the old count
    under the new version and serve it until the TTL runs out. Inside a
    transaction the caches are also evicted right away, so a read later in
    that same transaction sees its own writes.
    """
    user_ids = list(dict.fromkeys(user_ids))
    if not user_ids:
        return
    tags = [_user_tag(uid) for uid in user_ids]
    if transaction.get_connection().in_atomic_block:
        invalidate_tags(*tags)

    def publish():
        invalidate_tags(*tags)
        for uid in user_ids:
            notify_sse("notifications", uid)

    transaction.on_commit(publish, robust=True)


def _announce_created(notifs):
    """Tell each recipient's open pages that their notification exists."""
    for notif in notifs:
        emit(NotificationCreated, notif, actor=notif.actor)


def _queue_pushes(notifs):
    """Queue one push per notification once the surrounding transaction commits.

    Inside an open transaction the worker could run before the rows are
    visible, hit ``Notification.DoesNotExist`` and silently drop the push.
    Outside one, ``on_commit`` runs the callback immediately. One robust
    callback per notification, so a broker error on one dispatch neither
    swallows the others nor blocks unrelated on_commit callbacks.
    """
    for notif in notifs:
        # A lambda rather than functools.partial: Django's robust-callback
        # error logging reads callback.__qualname__, which partials lack.
        transaction.on_commit(
            lambda uuid=str(notif.uuid): send_push_notification.delay(uuid),
            robust=True,
        )


def notify(
    *,
    recipient,
    origin,
    icon="",
    title,
    body="",
    url="",
    actor=None,
    priority="normal",
    source=None,
):
    """Create a single notification, then wake the recipient and push it."""
    icon = _resolve_module_icon(origin, icon)
    source_kwargs = {source_field(source): source} if source is not None else {}
    notif = Notification.objects.create(
        recipient=recipient,
        origin=origin,
        icon=icon,
        title=title,
        body=body,
        url=url,
        actor=actor,
        priority=priority,
        **source_kwargs,
    )
    _announce([recipient.id])
    _announce_created([notif])
    if priority != "low":
        _queue_pushes([notif])
    return notif


def notify_many(
    *,
    recipients,
    origin,
    icon="",
    title,
    body="",
    url="",
    actor=None,
    priority="normal",
    source=None,
):
    """Create one notification per recipient, then wake and push each one."""
    icon = _resolve_module_icon(origin, icon)
    source_kwargs = {source_field(source): source} if source is not None else {}
    notifs = Notification.objects.bulk_create(
        [
            Notification(
                recipient=user,
                origin=origin,
                icon=icon,
                title=title,
                body=body,
                url=url,
                actor=actor,
                priority=priority,
                **source_kwargs,
            )
            for user in recipients
        ]
    )
    _announce(user.id for user in recipients)
    _announce_created(notifs)
    if priority != "low":
        _queue_pushes(notifs)
    return notifs


def notify_stream(
    *,
    recipient_ids,
    source,
    origin,
    title,
    body="",
    url="",
    actor=None,
    priority_map=None,
    default_priority="normal",
    icon="",
    stream="",
):
    """Merge-or-create notifications keyed on a source object.

    For each recipient with an existing unread notification for *source*,
    the row is updated in place (title/body/actor, priority upgraded only,
    created_at bumped so it rises in the list) and no push is sent - unless
    the incoming priority is high/urgent (a mention must not be swallowed by
    the merge). Everyone else gets a fresh row plus a push. This is the
    generic form of chat's per-conversation merge.

    *stream* narrows the merge to rows carrying the same channel: the
    reminder crons pass ``"reminder"`` so their daily refresh can never
    repurpose a mention or an invitation that happens to share the source.
    """
    recipient_ids = list(recipient_ids)
    if not recipient_ids:
        return []
    field = source_field(source)
    icon = _resolve_module_icon(origin, icon)
    priority_map = priority_map or {}

    existing = {
        n.recipient_id: n
        for n in Notification.objects.filter(
            recipient_id__in=recipient_ids,
            read_at__isnull=True,
            stream=stream,
            **{field: source},
        )
    }

    now = timezone.now()
    to_update, to_create, merged_to_push = [], [], []
    for uid in recipient_ids:
        priority = priority_map.get(uid, default_priority)
        notif = existing.get(uid)
        if notif:
            notif.title = title
            notif.body = body
            notif.url = url
            notif.actor = actor
            if _PRIORITY_RANK[priority] >= _PRIORITY_RANK["high"]:
                merged_to_push.append(notif)
            if _PRIORITY_RANK[priority] > _PRIORITY_RANK[notif.priority]:
                notif.priority = priority
            # auto_now_add only fires on INSERT, so setting created_at on the
            # update path is safe and intentional (bumps the row in the list).
            notif.created_at = now
            to_update.append(notif)
        else:
            to_create.append(
                Notification(
                    recipient_id=uid,
                    origin=origin,
                    icon=icon,
                    title=title,
                    body=body,
                    url=url,
                    actor=actor,
                    priority=priority,
                    stream=stream,
                    **{field: source},
                )
            )

    if to_update:
        Notification.objects.bulk_update(
            to_update, ["title", "body", "url", "actor", "priority", "created_at"]
        )
    if to_create:
        # uuid_v7_or_v4 runs at __init__, so pks exist before bulk_create.
        Notification.objects.bulk_create(to_create)

    _announce(recipient_ids)
    _announce_created(to_create)
    for notif in to_update:
        emit(NotificationUpdated, notif, actor=actor)
    _queue_pushes([n for n in to_create if n.priority != "low"] + merged_to_push)
    return to_update + to_create


def _set_read_at(notification, read_at, actor):
    """Write *read_at* unless the row already has that state.

    Decided by the database, not by *notification*, which was loaded before:
    another tab may have read it, unread it or deleted it since. Raises
    ``Notification.DoesNotExist`` when it was deleted.
    """
    rows = Notification.objects.filter(pk=notification.pk)
    # Reading touches an unread row only, unreading a read one only.
    changed = rows.filter(read_at__isnull=read_at is not None).update(read_at=read_at)
    if changed:
        notification.read_at = read_at
        _announce([notification.recipient_id])
        happened = NotificationUnread if read_at is None else NotificationRead
        emit(happened, notification, actor=actor)
        return
    stored = rows.values("read_at").first()
    if stored is None:
        raise Notification.DoesNotExist
    # Already in that state, maybe by another tab: answer it as stored.
    notification.read_at = stored["read_at"]


def _read(unread, *, actor=None):
    """Mark the notifications of *unread* read and say so of each. Returns
    how many.

    *actor* is who read them, None when what they were about settled by
    itself.
    """
    found = list(unread.filter(read_at__isnull=True).only("recipient_id"))
    if not found:
        return 0
    pks = [notif.pk for notif in found]
    now = timezone.now()
    # One transaction: the rows it marks are its own until it has read them
    # back, and no other request puts one back unread in between.
    with transaction.atomic():
        # Through *unread* again, not by identifier alone: a row that left it
        # since it was found (a mention raised it past a settle's ceiling)
        # stays unread.
        marked = unread.filter(pk__in=pks, read_at__isnull=True).update(read_at=now)
        if marked != len(found):
            # The rows carrying this very instant are the ones it marked.
            mine = set(
                Notification.objects.filter(pk__in=pks, read_at=now).values_list(
                    "pk", flat=True
                )
            )
            found = [notif for notif in found if notif.pk in mine]
    _announce(notif.recipient_id for notif in found)
    for notif in found:
        emit(NotificationRead, notif, actor=actor)
    return marked


def mark_read(notification, *, actor=None):
    """Mark one notification read, by *actor*, and refresh its recipient's
    count in every open tab. Raises ``Notification.DoesNotExist`` when it was
    deleted."""
    _set_read_at(notification, timezone.now(), actor)


def mark_all_read(user):
    """Mark every unread notification of *user* read. Returns how many."""
    return _read(Notification.objects.filter(recipient=user), actor=user)


def mark_unread(notification, *, actor=None):
    """Put one notification back among the unread ones, by *actor*, and
    refresh its recipient's count in every open tab. Raises
    ``Notification.DoesNotExist`` when it was deleted."""
    _set_read_at(notification, None, actor)


def delete_notification(notification, *, actor=None):
    """Delete one notification, by *actor*. ``announce_deleted`` says it."""
    # Read by the receiver of the deletion, which is not handed who did it.
    notification.deleted_by = actor
    notification.delete()


def announce_deleted(notification):
    """Say that *notification* is gone and refresh its recipient's count in
    every open tab. Called for every deleted row, however it went
    (``signals.handle_notification_deleted``)."""
    _announce([notification.recipient_id])
    emit(
        NotificationDeleted,
        # Its identifier is taken off the instance once the deletion ends,
        # before the event is built.
        {"uuid": notification.pk},
        actor=getattr(notification, "deleted_by", None),
        to=[notification.recipient_id],
    )


def mark_source_read(user, source):
    """Mark the user's unread notifications for *source* as read.

    Called from the endpoints where the user demonstrably views the source
    (conversation mark-read, file comments, task comments, event and poll
    detail). Returns the number of rows marked.
    """
    field = source_field(source)
    return _read(
        Notification.objects.filter(recipient=user, **{field: source}), actor=user
    )


def mark_sources_read(user, sources):
    """Batch form of mark_source_read for a page of same-typed sources.

    Sources must share a model; the field is derived from the first one. Used
    where the user demonstrably sees many objects at once, such as a page of
    the mail message list. Returns the number of rows marked.
    """
    sources = list(sources)
    if not sources:
        return 0
    field = source_field(sources[0])
    return _read(
        Notification.objects.filter(
            recipient=user, **{f"{field}__in": [s.pk for s in sources]}
        ),
        actor=user,
    )


def has_unread_from(user, sources):
    """Whether *user* (or their pk) has an unread notification for one of
    *sources*: whether ``mark_sources_read`` would mark anything.

    Reads only, for a caller that opens its transaction once it knows there is
    something to write. Sources must share a model.
    """
    sources = list(sources)
    if not sources:
        return False
    field = source_field(sources[0])
    return Notification.objects.filter(
        recipient=user,
        read_at__isnull=True,
        **{f"{field}__in": [s.pk for s in sources]},
    ).exists()


def settle_sources(sources, *, max_priority=None):
    """Mark every recipient's unread notifications for *sources* as read.

    ``mark_source_read``/``mark_sources_read`` record that one user saw a
    source; this records that the sources resolved themselves (task completed,
    due date pushed back), so their notifications are settled for everyone.

    ``max_priority`` bounds what gets settled: pass ``"normal"`` to leave
    high/urgent rows untouched - completing a task proves its due reminder is
    moot, not that its mentions were seen. Sources must share a model.
    Returns the number of rows marked.
    """
    sources = list(sources)
    if not sources:
        return 0
    field = source_field(sources[0])
    # Cross-recipient writes deserve a hard guard: with mixed models the
    # __in filter below would silently settle the wrong rows.
    if any(source_field(s) != field for s in sources[1:]):
        raise ValueError("settle_sources requires sources of a single model")
    qs = Notification.objects.filter(**{f"{field}__in": [s.pk for s in sources]})
    if max_priority is not None:
        ceiling = _PRIORITY_RANK[max_priority]
        qs = qs.filter(
            priority__in=[p for p, rank in _PRIORITY_RANK.items() if rank <= ceiling]
        )
    return _read(qs)


@cached(
    key=lambda user: f"notif:unread:{user.pk}",
    ttl=_UNREAD_TTL,
    tags=lambda user: [_user_tag(user.pk)],
)
def get_unread_count(user):
    return Notification.objects.filter(recipient=user, read_at__isnull=True).count()


@cached(
    key=lambda user: f"notif:badges:{user.pk}",
    ttl=_UNREAD_TTL,
    tags=lambda user: [_user_tag(user.pk)],
)
def get_unread_badges(user):
    """Per-module unread counts for the dashboard tiles.

    Returns ``{origin: {"count": n, "url": deep_link}}``. ``url`` is set only
    when the module has exactly one unread notification carrying a url, so
    the tile can open that item directly; with several the target is
    ambiguous and the tile falls back to the module home.
    """
    unread = Notification.objects.filter(recipient=user, read_at__isnull=True)
    badges = {
        row["origin"]: {"count": row["n"], "url": None}
        for row in unread.values("origin").annotate(n=Count("uuid"))
    }
    singles = [origin for origin, b in badges.items() if b["count"] == 1]
    for origin, url in unread.filter(origin__in=singles).values_list("origin", "url"):
        badges[origin]["url"] = url or None
    return badges
