"""Task references (WR-42) written in a text, turned into links to the task.

Any module that renders text a person wrote (a task description, a comment,
a chat message) passes its HTML through here. A reference becomes a link only
for a reader who can open the task: one they cannot open stays plain text,
exactly like one naming no task, so the page never tells the two apart.
"""

import re

from django.db.models import CharField, Value
from django.db.models.functions import Cast, Concat
from django.utils.html import format_html

from ..queries import visible_tasks

# Uppercase keys only: in running text "covid-19" or "utf-8" is not a task.
# Not after a slash, a dot, a # or an @ (a path, a file name, an anchor, a
# mention), and not glued to a following word or to a file extension.
REFERENCE_IN_TEXT_RE = re.compile(
    r"(?<![\w/#@.-])([A-Z][A-Z0-9]{1,9})-([0-9]{1,9})(?![\w-]|\.\w)"
)

# What a reference inside them would mean is the author's business: code shows
# the text as written, and a link already goes somewhere.
_UNLINKED_ELEMENTS = frozenset({"a", "code", "pre"})
_TAG_RE = re.compile(r"(<[^>]*>)")
_TAG_NAME_RE = re.compile(r"^<(/?)([a-zA-Z][a-zA-Z0-9]*)")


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


def _link_text(text, reachable):
    def _sub(match):
        task = reachable.get(canonical_reference(*match.groups()))
        return _task_link(match.group(0), task) if task else match.group(0)

    return REFERENCE_IN_TEXT_RE.sub(_sub, text)


def link_references(html, reachable):
    """*html* with each reference in *reachable* turned into a link to its task.

    *html* is markup our renderers produced: text in it is escaped, so every
    ``<`` opens a tag. A reference contains nothing escaping rewrites, so it
    reads the same in the escaped text as in the source. Text inside code and
    inside an existing link is left alone.
    """
    if not reachable or not html:
        return html
    parts = _TAG_RE.split(html)
    unlinked_depth = 0
    for index, part in enumerate(parts):
        if index % 2:
            tag = _TAG_NAME_RE.match(part)
            if tag and tag.group(2).lower() in _UNLINKED_ELEMENTS:
                unlinked_depth += -1 if tag.group(1) else 1
                unlinked_depth = max(unlinked_depth, 0)
        elif part and not unlinked_depth:
            parts[index] = _link_text(part, reachable)
    return "".join(parts)


def link_task_references(user, html, text):
    """*html*, rendered from *text*, with the tasks *user* can open linked."""
    return link_references(html, reachable_references(user, [text]))
