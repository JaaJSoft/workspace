"""Task-to-task links: creation rules, per-viewer serialization, blocked cue."""

from django.db import IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils.translation import gettext, gettext_noop

from ..events import LinkCreated, LinkDeleted
from ..models import Task, TaskEvent, TaskLink, TaskStatus
from ..queries import user_project_ids
from .announcements import announce, project_readers
from .events import link_direction_label, record_task_event
from .members import ProjectRuleError

# Relation names the API accepts, from the anchor task's perspective. A
# reversed relation stores the canonical type with the ends swapped, so
# "A is blocked by B" and "B blocks A" land on the same row.
RELATIONS = {
    "blocks": (TaskLink.Type.BLOCKS, False),
    "blocked_by": (TaskLink.Type.BLOCKS, True),
    "duplicates": (TaskLink.Type.DUPLICATES, False),
    "duplicated_by": (TaskLink.Type.DUPLICATES, True),
    "relates_to": (TaskLink.Type.RELATES_TO, False),
}

# Display labels per canonical type: (source perspective, target perspective).
LINK_LABELS = {
    TaskLink.Type.BLOCKS: ("blocks", "is blocked by"),
    TaskLink.Type.DUPLICATES: ("duplicates", "is duplicated by"),
    TaskLink.Type.RELATES_TO: ("relates to", "relates to"),
}


_DUPLICATE_DETAIL = gettext_noop("These tasks are already linked with this type.")


def _same_type_link_exists(source, target, canonical):
    return TaskLink.objects.filter(
        Q(source=source, target=target) | Q(source=target, target=source),
        type=canonical,
    ).exists()


def create_link(anchor, other, relation, *, actor=None):
    """Link *anchor* to *other* per *relation* (a RELATIONS key).

    Raises ProjectRuleError on a self-link, an existing same-type link in
    either direction, or a ``blocks`` link that would close a cycle. Both
    tasks must carry their project in cache (the events snapshot references).

    Runs in a transaction that locks both task rows first, so concurrent
    creates between the same pair - same direction or reversed, which no DB
    constraint covers - serialize on the duplicate and cycle checks instead
    of slipping past them together.
    """
    canonical, is_reversed = RELATIONS[relation]
    source, target = (other, anchor) if is_reversed else (anchor, other)
    if source.pk == target.pk:
        raise ProjectRuleError(gettext("A task cannot be linked to itself."))
    with transaction.atomic():
        # Deterministic lock order (by pk): two opposite-direction creates
        # would otherwise lock the rows in opposite order and deadlock.
        list(
            Task.objects.select_for_update()
            .filter(pk__in=(source.pk, target.pk))
            .order_by("pk")
        )
        if _same_type_link_exists(source, target, canonical):
            raise ProjectRuleError(gettext(_DUPLICATE_DETAIL))
        if canonical == TaskLink.Type.BLOCKS and _reaches_through_blocks(
            target, source
        ):
            raise ProjectRuleError(gettext("This link would make a task block itself."))
        try:
            link = TaskLink.objects.create(
                source=source, target=target, type=canonical, created_by=actor
            )
        except IntegrityError:
            # Same-direction race on backends where the row locks don't
            # serialize the pre-check; the unique constraint is the backstop.
            raise ProjectRuleError(gettext(_DUPLICATE_DETAIL)) from None
        _record_link_events(link, TaskEvent.Type.LINKED, actor)
        _announce_link(LinkCreated, link, actor)
    return link


def _reaching_both(project, other):
    return set(project_readers(project)) & set(project_readers(other))


def _announce_link(event_cls, link, actor):
    """Told to those who see the link, naming the task it starts from.

    A link between two projects shows to whoever reaches both
    (``links_for_task``), and they alone are told: once per project, naming
    that project's own task. Someone who reaches one of the two must not
    learn that the link exists.
    """
    source, target = link.source, link.target
    if source.project_id == target.project_id:
        announce(event_cls, source.project, actor=actor, uuid=link.pk, task=source.pk)
        return

    def tell():
        told = _reaching_both(source.project, target.project)
        for end in (source, target):
            announce(
                event_cls, end.project, actor=actor, to=told, uuid=link.pk, task=end.pk
            )

    # Read once the write has committed, like the rest of an announcement.
    transaction.on_commit(tell, robust=True)


def announce_links_going_with(project, tasks, *, actor=None):
    """Say of the links to other projects that *tasks*, about to be deleted
    from *project*, take along that they are gone.

    *project* hears of the tasks themselves, which speaks for their links.
    The project at the other end of a link is told nothing of those tasks,
    and those who saw the link from there, reaching both projects, would
    keep a link that is no more.
    """
    links = (
        TaskLink.objects.filter(Q(source__in=tasks) | Q(target__in=tasks))
        .exclude(source__project=F("target__project"))
        .select_related("source__project", "target__project")
    )
    # Read before the deletion: a deleted project has no reader left to ask.
    seeing = {}
    for link in links:
        staying = link.target if link.source.project_id == project.pk else link.source
        if staying.project_id not in seeing:
            seeing[staying.project_id] = _reaching_both(project, staying.project)
        announce(
            LinkDeleted,
            staying.project,
            actor=actor,
            to=seeing[staying.project_id],
            uuid=link.pk,
            task=staying.pk,
        )


def delete_link(link, *, actor=None):
    """Remove *link*, leaving an UNLINKED event on both ends.

    Atomic: the events and the delete commit or roll back together. A link
    another request deleted since it was read records nothing more.
    """
    with transaction.atomic():
        deleted, _ = TaskLink.objects.filter(pk=link.pk).delete()
        if deleted:
            _record_link_events(link, TaskEvent.Type.UNLINKED, actor)
            _announce_link(LinkDeleted, link, actor)


def _reaches_through_blocks(start, wanted):
    """True when *wanted* is reachable from *start* along ``blocks`` edges.

    Breadth-first, one query per depth level: blocking chains are shallow in
    practice, and a recursive CTE would not be portable to SQLite through
    the ORM.
    """
    seen = {start.pk}
    frontier = [start.pk]
    while frontier:
        step = set(
            TaskLink.objects.filter(
                type=TaskLink.Type.BLOCKS, source_id__in=frontier
            ).values_list("target_id", flat=True)
        )
        if wanted.pk in step:
            return True
        frontier = list(step - seen)
        seen |= step
    return False


def _record_link_events(link, event_type, actor):
    """One event per end, so both activity feeds carry the change.

    The direction label and the other end's reference are snapshotted in the
    value fields, so the entry stays readable after either task is deleted.
    The other end's identity goes in the ref fields - its project in
    ``from_ref``, the task in ``to_ref`` - so a feed can tell whether its
    viewer may read that reference (``visible_task_events_q``).
    """
    forward, backward = LINK_LABELS[TaskLink.Type(link.type)]
    for task, label, other in (
        (link.source, forward, link.target),
        (link.target, backward, link.source),
    ):
        record_task_event(
            task,
            type=event_type,
            actor=actor,
            from_value=label,
            to_value=other.reference,
            from_ref=other.project_id,
            to_ref=other.pk,
        )


# The RELATIONS name of a link read from its source (False) or its target.
_RELATION_NAMES = {pair: name for name, pair in RELATIONS.items()}


def link_seen_from(link, task):
    """*link* as *task*, one of its ends, sees it: the relation and its
    label read from *task* to the other end.

    Both ends carry their project and their status in cache.
    """
    outward = link.source_id == task.pk
    canonical = TaskLink.Type(link.type)
    forward, backward = LINK_LABELS[canonical]
    # A relation that reads the same both ways has one name.
    relation = (
        _RELATION_NAMES.get((canonical, not outward))
        or _RELATION_NAMES[(canonical, False)]
    )
    return {
        "uuid": link.uuid,
        "relation": relation,
        "label": link_direction_label(forward if outward else backward),
        "task": link.target if outward else link.source,
    }


def links_for_task(user, task):
    """*task*'s links for one viewer, each as *task* sees it.

    Both directions fold into one list; a link whose other end sits in a
    project the viewer cannot access is dropped entirely - its existence
    must not leak.
    """
    accessible = None
    items = []
    links = (
        TaskLink.objects.filter(Q(source=task) | Q(target=task))
        .select_related(
            "source__project", "source__status", "target__project", "target__status"
        )
        .order_by("created_at")
    )
    for link in links:
        seen = link_seen_from(link, task)
        if seen["task"].project_id != task.project_id:
            if accessible is None:
                accessible = set(user_project_ids(user))
            if seen["task"].project_id not in accessible:
                continue
        items.append(seen)
    return items


def annotate_blocked(qs, user):
    """Annotate a task queryset with ``is_blocked``: some open (not done)
    task that *user* can see blocks it. Done blockers don't count - a
    resolved dependency no longer stands in the way - and neither do
    blockers in a project the user cannot access, which ``links_for_task``
    hides: the badge must not reveal a link the panel does not show."""
    open_blockers = TaskLink.objects.filter(
        type=TaskLink.Type.BLOCKS,
        target=OuterRef("pk"),
        source__project_id__in=user_project_ids(user),
    ).exclude(source__status__category=TaskStatus.Category.DONE)
    return qs.annotate(is_blocked=Exists(open_blockers))
