"""Storage analysis: what takes up space under a folder (or an account root).

Every figure comes out of an aggregate query over the subtree - categories,
per-subfolder totals, largest files and duplicate groups - so the cost grows
with the number of *folders* and result rows, never with the number of files.
"""

from dataclasses import dataclass

from django.db.models import (
    Case,
    Count,
    F,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
    Window,
)
from django.db.models.functions import Coalesce, Concat, RowNumber
from django.utils.translation import gettext, gettext_lazy

from workspace.common.text import fold_text

from ..models import File, tree_q
from ..queries import FilePermission, get_permission, reads_full_path, visible_path
from .conversions import conversion_filters
from .scanning.policy import exclude_blocked

LARGEST_FILES_LIMIT = 20
DUPLICATE_GROUPS_LIMIT = 20
# Copies listed per duplicate group; the rest is reported as a count.
DUPLICATE_COPIES_LIMIT = 10
# Longest accepted search string (a path fragment, matched case-insensitively).
QUERY_MAX_LENGTH = 100
# Slices kept in the category chart; everything past that folds into "Other".
CATEGORY_SLICES = 6

# What a one-click cleanup acts on (``cleanup_files``): every copy of a
# duplicate group but the one kept, or every file a conversion makes smaller.
EXTRA_COPIES = "extra_copies"
OPTIMIZABLE = "optimizable"
CLEANUP_TYPES = (EXTRA_COPIES, OPTIMIZABLE)

# Display metadata per ``File.category`` value. The chart colours are daisyUI
# text tokens so the SVG follows the theme; they diverge from the icon colours
# of ``filetype`` on purpose - there, four groups share the same muted grey,
# which would make adjacent slices indistinguishable.
CATEGORY_META = {
    "image": {
        "label": gettext_lazy("Images"),
        "icon": "image",
        "css_class": "text-success",
    },
    "video": {
        "label": gettext_lazy("Videos"),
        "icon": "video",
        "css_class": "text-error",
    },
    "audio": {
        "label": gettext_lazy("Audio"),
        "icon": "music",
        "css_class": "text-secondary",
    },
    "document": {
        "label": gettext_lazy("Documents"),
        "icon": "file-text",
        "css_class": "text-primary",
    },
    "archive": {
        "label": gettext_lazy("Archives"),
        "icon": "file-archive",
        "css_class": "text-warning",
    },
    "code": {
        "label": gettext_lazy("Code"),
        "icon": "file-code",
        "css_class": "text-info",
    },
    "text": {
        "label": gettext_lazy("Text"),
        "icon": "file-type",
        "css_class": "text-accent",
    },
    "font": {
        "label": gettext_lazy("Fonts"),
        "icon": "type",
        "css_class": "text-neutral",
    },
    "executable": {
        "label": gettext_lazy("Executables"),
        "icon": "binary",
        "css_class": "text-neutral",
    },
    "application": {
        "label": gettext_lazy("Applications"),
        "icon": "file",
        "css_class": "text-neutral",
    },
}
OTHER_META = {
    "label": gettext_lazy("Other"),
    "icon": "file-question",
    "css_class": "text-base-content/40",
}


@dataclass(frozen=True)
class StorageScope:
    """The subtree being analysed.

    ``folder`` is ``None`` for the user's personal root. A group root folder
    (``group`` set, ``parent`` null) is treated as a root too: it gets the
    trash figures of the group.
    """

    user: object
    folder: File | None
    # The viewer's permission on ``folder``, which decides the paths they may
    # read (``reads_full_path``). The personal root is their own.
    permission: int | None = None

    @property
    def full_paths(self):
        return self.folder is None or reads_full_path(self.permission)

    @property
    def query_field(self):
        """The column a search matches: the path, or the name alone when the
        path names folders the viewer may not read - a search on the path
        would let them probe for those names."""
        return "path" if self.full_paths else "name"

    @property
    def group(self):
        return self.folder.group if self.folder is not None else None

    @property
    def can_clean(self):
        """Whether the viewer may change what the scope holds."""
        return self.folder is None or (
            self.permission is not None and self.permission >= FilePermission.EDIT
        )

    @property
    def is_root(self):
        return self.folder is None or (
            self.folder.group_id is not None and self.folder.parent_id is None
        )

    def own_tree_q(self):
        """Every row of the tree the scope lies in, trashed or not."""
        if self.folder is None:
            return tree_q(self.user.pk, None)
        return tree_q(self.folder.owner_id, self.folder.group_id)

    def tree_q(self):
        """Filter matching every live node strictly below the scope."""
        q = self.own_tree_q() & Q(deleted_at__isnull=True)
        if self.folder is None:
            return q
        path = self.folder.path
        return q & Q(path__startswith=f"{path}/")

    def files_q(self):
        """Filter matching every live file strictly below the scope."""
        return self.tree_q() & Q(node_type=File.NodeType.FILE)

    def trash_q(self):
        if self.group is not None:
            return Q(group=self.group, deleted_at__isnull=False)
        return Q(owner=self.user, group__isnull=True, deleted_at__isnull=False)


def _files(scope):
    return File.objects.filter(scope.files_q())


def _totals(qs):
    return qs.aggregate(size=Coalesce(Sum("size"), 0), count=Count("pk"))


def category_breakdown(scope):
    rows = list(
        _files(scope)
        .values("category")
        .annotate(size=Coalesce(Sum("size"), 0), count=Count("pk"))
        .order_by("-size")
    )
    entries = []
    other = {"key": "other", "size": 0, "count": 0, **OTHER_META}
    for row in rows:
        meta = CATEGORY_META.get(row["category"])
        if meta is None or len(entries) >= CATEGORY_SLICES:
            other["size"] += row["size"]
            other["count"] += row["count"]
            continue
        entries.append(
            {"key": row["category"], "size": row["size"], "count": row["count"], **meta}
        )
    if other["count"]:
        entries.append(other)
    total = sum(e["size"] for e in entries)
    for entry in entries:
        entry["percent"] = round(100 * entry["size"] / total, 1) if total else 0.0
    return entries


def subfolder_breakdown(scope):
    """Direct child folders with their recursive size, largest first.

    Files sitting directly in the folder are reported as one extra entry
    (``uuid`` None) so the rows add up to the folder total; ``percent`` is
    each row's share of that total.
    """
    if scope.folder is None:
        children = File.objects.filter(scope.own_tree_q(), parent__isnull=True)
    else:
        children = File.objects.filter(parent=scope.folder)
    children = children.filter(deleted_at__isnull=True)

    # Correlated aggregate over the child's subtree. The constant ``one``
    # annotation is what the subquery groups by, so it collapses to a
    # single row per outer folder.
    descendants = File.objects.filter(
        path__startswith=Concat(OuterRef("path"), Value("/")),
        node_type=File.NodeType.FILE,
        deleted_at__isnull=True,
    ).filter(scope.own_tree_q())
    descendants = descendants.order_by().annotate(one=Value(1)).values("one")

    folders = (
        children.filter(node_type=File.NodeType.FOLDER)
        .annotate(
            tree_size=Coalesce(
                Subquery(descendants.annotate(s=Sum("size")).values("s")[:1]), 0
            ),
            tree_count=Coalesce(
                Subquery(descendants.annotate(c=Count("pk")).values("c")[:1]), 0
            ),
        )
        .order_by("-tree_size", "name")
    )
    entries = [
        {
            "uuid": str(f.uuid),
            "name": f.name,
            "icon": f.icon or "folder",
            "color": f.color or "text-warning",
            "size": f.tree_size,
            "count": f.tree_count,
        }
        for f in folders
    ]
    loose = _totals(children.filter(node_type=File.NodeType.FILE))
    if loose["count"]:
        entries.append(
            {
                "uuid": None,
                "name": gettext("Files in this folder"),
                "icon": "file",
                "color": "text-base-content/60",
                "size": loose["size"],
                "count": loose["count"],
            }
        )
    entries.sort(key=lambda e: e["size"], reverse=True)
    total = sum(e["size"] for e in entries)
    for entry in entries:
        entry["percent"] = round(100 * entry["size"] / total, 1) if total else 0.0
    return entries


def _file_entry(scope, f, query=None):
    path = f.path if scope.full_paths else f.name
    return {
        "uuid": str(f.uuid),
        "name": f.name,
        "path": path,
        "size": f.size or 0,
        "type": f.type,
        "category": f.category,
        "parent": str(f.parent_id) if f.parent_id else None,
        "matches": bool(query) and fold_text(query) in fold_text(path),
    }


def largest_files(scope, *, category=None, query=None, limit=LARGEST_FILES_LIMIT):
    """Biggest files of the subtree, optionally narrowed to a category and
    to paths containing *query*, ignoring case and accents."""
    qs = _files(scope)
    if category:
        qs = qs.filter(category=category)
    if query:
        qs = qs.filter(**{f"{scope.query_field}__ficontains": query})
    qs = qs.order_by("-size", "name").only(
        "uuid", "name", "path", "size", "type", "category", "parent"
    )[:limit]
    return [_file_entry(scope, f, query) for f in qs]


def duplicate_groups(scope, *, query=None, limit=DUPLICATE_GROUPS_LIMIT):
    """Same-content files (2+ live copies), by wasted bytes descending.

    Copies are matched on the content hash *and* the size: the size costs
    nothing to compare and rules out both a hash collision and a hash that
    went stale while the blob changed underneath it.

    With *query*, only groups where at least one copy's path contains it
    are kept - but every copy of such a group is still listed, so the user
    can pick which one to keep.
    """
    groups = (
        _files(scope)
        .exclude(content_hash="")
        .values("content_hash", "size")
        .annotate(copies=Count("pk"))
        .filter(copies__gt=1)
    )
    if query:
        groups = groups.annotate(
            matching=Count(
                "pk", filter=Q(**{f"{scope.query_field}__ficontains": query})
            )
        ).filter(matching__gt=0)
    groups = list(
        groups.annotate(wasted=F("size") * (F("copies") - 1)).order_by(
            "-wasted", "content_hash"
        )[:limit]
    )
    if not groups:
        return []
    keys = {(g["content_hash"], g["size"]): [] for g in groups}
    match = Q()
    for content_hash, size in keys:
        match |= Q(content_hash=content_hash, size=size)
    # Ranked the way a cleanup picks the copy it keeps, so that one is always
    # among the copies listed.
    copies = (
        _ranked_copies(scope.files_q(), match)
        .filter(rank__lte=DUPLICATE_COPIES_LIMIT)
        .order_by("path")
        .only(
            "uuid", "name", "path", "size", "type", "category", "parent", "content_hash"
        )
    )
    for f in copies:
        entry = _file_entry(scope, f, query)
        entry["is_kept"] = f.rank == 1
        keys[(f.content_hash, f.size)].append(entry)
    return [
        {
            "content_hash": g["content_hash"],
            "size": g["size"] or 0,
            "copies": g["copies"],
            "wasted": g["wasted"] or 0,
            "files": keys[(g["content_hash"], g["size"])],
            "omitted": g["copies"] - len(keys[(g["content_hash"], g["size"])]),
        }
        for g in groups
    ]


def _ranked_copies(files_q, match=None, keep=()):
    """The hashed files of *files_q* (narrowed by *match*), each ranked within
    its group of identical copies: 1 is the copy a cleanup keeps - one of
    *keep* when the group holds one, else the oldest."""
    kept_first = [F("created_at").asc(), F("path").asc()]
    if keep:
        kept_first.insert(
            0, Case(When(pk__in=list(keep), then=Value(0)), default=Value(1)).asc()
        )
    copies = File.objects.filter(files_q).exclude(content_hash="")
    if match is not None:
        copies = copies.filter(match)
    return copies.annotate(
        rank=Window(
            RowNumber(),
            partition_by=[F("content_hash"), F("size")],
            order_by=kept_first,
        )
    )


def cleanup_files(scope, cleanup_type, *, keep=(), content_hash=None):
    """The files a one-click cleanup of *scope* acts on, in path order.

    ``EXTRA_COPIES``: every copy of a group of identical files but the one
    kept (``_ranked_copies``), of one group when *content_hash* names it.
    ``OPTIMIZABLE``: every file a conversion takes, quarantined ones aside.
    """
    if cleanup_type == EXTRA_COPIES:
        match = Q(content_hash=content_hash) if content_hash else None
        copies = _ranked_copies(scope.files_q(), match, keep)
        return copies.filter(rank__gt=1).order_by("path")
    taken = Q()
    for _conversion, converted in conversion_filters():
        taken |= converted
    return exclude_blocked(_files(scope).filter(taken)).order_by("path")


def cleanup_summary(scope):
    """What the one-click cleanups of *scope* would act on, and reclaim."""
    groups = (
        _files(scope)
        .exclude(content_hash="")
        .values("content_hash", "size")
        .annotate(copies=Count("pk"))
        .filter(copies__gt=1)
    )
    extra = groups.aggregate(
        groups=Count("content_hash"),
        count=Coalesce(Sum(F("copies") - 1), 0),
        size=Coalesce(Sum(F("size") * (F("copies") - 1)), 0),
    )
    optimizable = {"count": 0, "size": 0, "saving": 0}
    for conversion, converted in conversion_filters():
        totals = _totals(exclude_blocked(_files(scope).filter(converted)))
        optimizable["count"] += totals["count"]
        optimizable["size"] += totals["size"]
        optimizable["saving"] += int(totals["size"] * conversion.expected_saving)
    return {EXTRA_COPIES: extra, OPTIMIZABLE: optimizable}


def _trash_count(scope):
    return File.objects.filter(scope.trash_q(), node_type=File.NodeType.FILE).count()


def _scope_quota(scope):
    """The limit that applies to this scope's bucket, or None.

    Only a root scope has a bucket: a sub-folder is part of its owner's or its
    group's total, never a quota of its own.
    """
    from .quota import effective_group_quota, effective_quota

    if scope.folder is None:
        return effective_quota(scope.user)
    if scope.is_root and scope.group is not None:
        return effective_group_quota(scope.group)
    return None


def _scope_bucket(scope):
    """What the bucket of a root scope holds, trash included (unlike
    total_size), and what its trash holds; None for a sub-folder."""
    from .quota import group_breakdown, personal_breakdown

    if scope.folder is None:
        return personal_breakdown(scope.user)
    if scope.is_root:
        return group_breakdown(scope.group)
    return None


def storage_scope(user, folder=None):
    """The scope of *folder*, or of *user*'s personal root; the caller has
    checked they may open it."""
    permission = None if folder is None else get_permission(user, folder)
    return StorageScope(user=user, folder=folder, permission=permission)


def analyze_storage(user, folder=None, *, category=None, query=None):
    """Return the storage breakdown of *folder* (or the user's root).

    The caller is responsible for the access check on *folder*; the scope
    only decides which rows belong to the subtree. *category* and *query*
    narrow the largest-files list (and *query* the duplicate groups); the
    totals, categories and sub-folders always describe the whole subtree.
    """
    query = (query or "").strip()[:QUERY_MAX_LENGTH] or None
    scope = storage_scope(user, folder)
    permission = scope.permission
    totals = _totals(_files(scope))
    folder_count = (
        File.objects.filter(scope.tree_q(), node_type=File.NodeType.FOLDER)
        .order_by()
        .count()
    )
    duplicates = duplicate_groups(scope, query=query)
    bucket = _scope_bucket(scope)
    used, trashed = bucket or (None, None)
    result = {
        "folder": (
            {
                "uuid": str(folder.uuid),
                "name": folder.name,
                "path": visible_path(folder, permission),
                # Above a shared root sits the owner's private tree.
                "parent": (
                    str(folder.parent_id)
                    if folder.parent_id and scope.full_paths
                    else None
                ),
                "group": folder.group.name if folder.group_id else None,
            }
            if folder is not None
            else None
        ),
        "is_root": scope.is_root,
        "total_size": totals["size"],
        "file_count": totals["count"],
        "folder_count": folder_count,
        "categories": category_breakdown(scope),
        "subfolders": subfolder_breakdown(scope),
        "largest_files": largest_files(scope, category=category, query=query),
        "largest_files_category": category or None,
        "query": query,
        "duplicates": duplicates,
        "duplicates_truncated": len(duplicates) >= DUPLICATE_GROUPS_LIMIT,
        "trash": ({"size": trashed, "count": _trash_count(scope)} if bucket else None),
        "can_clean": scope.can_clean,
        "cleanup": cleanup_summary(scope),
        "quota": _scope_quota(scope),
        "quota_used": used,
    }
    return result
