"""Task references (WR-42) written in a text, turned into links to the task.

Any module that renders text a person wrote (a task description, a comment,
a chat message) passes its HTML through here. A reference becomes a link only
for a reader who can open the task: one they cannot open stays plain text,
exactly like one naming no task, so the page never tells the two apart.
"""

import bisect
from collections import defaultdict

import regex
from django.db.models import CharField, Value
from django.db.models.functions import Cast, Concat
from django.utils.html import format_html

from ..queries import visible_tasks

# Uppercase keys only: in running text "covid-19" or "utf-8" is not a task.
# Not inside a path, after a dot, a # or an @ (a file name, an anchor, a
# mention), and not glued to a following word or to a file extension.
REFERENCE_IN_TEXT_RE = regex.compile(
    r"(?<![\w/#@.-])([A-Z][A-Z0-9]{1,9})-([0-9]{1,9})(?![\w/-]|\.\w)"
)
# A plain-text comment leaves its addresses unlinked; a query value is no task.
_URL_RE = regex.compile(r"(?:https?://|www\.)\S+", regex.IGNORECASE)

# What a reference inside them would mean is the author's business: code shows
# the text as written, and a link already goes somewhere.
_UNLINKED_ELEMENTS = frozenset({"a", "code", "pre"})
# Markup inside a line: the words on both sides of one of these tags are read
# together, so **WR-42**.txt stays a file name. Any other tag ends a word.
_INLINE_ELEMENTS = frozenset(
    {"a", "abbr", "b", "code", "del", "em", "i", "mark", "s", "small", "span"}
    | {"strong", "sub", "sup", "u"}
)
_TAG_RE = regex.compile(r"(<[^>]*>)")
_TAG_NAME_RE = regex.compile(r"^<(/?)([a-zA-Z][a-zA-Z0-9]*)")


def canonical_reference(key, number):
    return f"{key.upper()}-{int(number)}"


def references_in(texts):
    """Every reference written in *texts*, canonical (WR-042 is WR-42)."""
    found = set()
    for text in texts:
        if text:
            found.update(
                canonical_reference(*match.groups())
                for match in REFERENCE_IN_TEXT_RE.finditer(text)
            )
    return found


def named_tasks(tasks, references):
    """The rows of *tasks* that *references* (canonical) name, any number of them.

    Each column is narrowed by its own ``__in`` so an index serves the query,
    then the pair is matched whole: WR-7 and AB-42 must not bring WR-42 back.
    """
    pairs = [reference.rsplit("-", 1) for reference in references]
    return (
        tasks.filter(
            project__key__in={key for key, _ in pairs},
            number__in={int(number) for _, number in pairs},
        )
        .annotate(
            reference_text=Concat(
                "project__key",
                Value("-"),
                Cast("number", output_field=CharField()),
                output_field=CharField(),
            )
        )
        .filter(reference_text__in=list(references))
    )


def reachable_references(user, texts):
    """``{"WR-42": task}`` for the references of *texts* that *user* can open.

    The same queries for all of them, whatever the number of texts: a page
    of comments or messages resolves at once.
    """
    references = references_in(texts)
    if not references or not getattr(user, "is_authenticated", False):
        return {}
    tasks = (
        named_tasks(visible_tasks(user), references)
        .select_related("project")
        .order_by()
    )
    return {
        canonical_reference(task.project.key, task.number): task
        for task in tasks.only("uuid", "number", "title", "project__key")
    }


def _task_link(token, task):
    return format_html(
        '<a href="{}" class="task-reference" data-task="{}" data-project="{}"'
        ' title="{}">{}</a>',
        task.get_absolute_url(),
        task.uuid,
        task.project_id,
        task.title,
        token,
    )


def _visible_text(parts):
    """The text *parts* (from ``_TAG_RE.split``) show, inline tags read through.

    Returns the text and, for each text part, ``(start, index, linkable)``:
    where it starts in the text, its index in *parts*, and whether it sits
    outside code and links. A tag that is not inline counts as one line break.
    """
    pieces, segments = [], []
    offset = unlinked_depth = 0
    for index, part in enumerate(parts):
        if index % 2 == 0:
            segments.append((offset, index, not unlinked_depth))
            pieces.append(part)
            offset += len(part)
            continue
        tag = _TAG_NAME_RE.match(part)
        name = tag.group(2).lower() if tag else ""
        if name in _UNLINKED_ELEMENTS:
            unlinked_depth = max(unlinked_depth + (-1 if tag.group(1) else 1), 0)
        if name not in _INLINE_ELEMENTS:
            pieces.append("\n")
            offset += 1
    return "".join(pieces), segments


def link_references(html, reachable):
    """*html* with each reference in *reachable* turned into a link to its task.

    *html* is markup our renderers produced: text in it is escaped, so every
    ``<`` opens a tag. A reference contains nothing escaping rewrites, so it
    reads the same in the escaped text as in the source. Text inside code, an
    existing link or an address is left alone, and a reference is read with
    the words around it, whatever inline markup separates them.
    """
    if not reachable or not html:
        return html
    parts = _TAG_RE.split(html)
    text, segments = _visible_text(parts)
    starts = [start for start, _, _ in segments]
    # Addresses are blanked out, offsets kept: nothing in one can match. The
    # blank is a word character, as the address's first letter was, so a
    # reference glued to its start stays glued.
    text = _URL_RE.sub(lambda match: "_" * len(match.group(0)), text)
    links = defaultdict(list)
    for match in REFERENCE_IN_TEXT_RE.finditer(text):
        task = reachable.get(canonical_reference(*match.groups()))
        if task is None:
            continue
        start, index, linkable = segments[
            bisect.bisect_right(starts, match.start()) - 1
        ]
        if linkable and match.end() <= start + len(parts[index]):
            links[index].append((match.start() - start, match.end() - start, task))
    for index, found in links.items():
        part, pieces, cursor = parts[index], [], 0
        for begin, end, task in found:
            pieces += [part[cursor:begin], _task_link(part[begin:end], task)]
            cursor = end
        parts[index] = "".join(pieces) + part[cursor:]
    return "".join(parts)


def link_task_references(user, html, text):
    """*html*, rendered from *text*, with the tasks *user* can open linked."""
    return link_references(html, reachable_references(user, [text]))
