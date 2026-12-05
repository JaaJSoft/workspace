"""Keep the full-text search document of a file in step with it.

Subscribed to the events Files announces: a creation, new content, a rename
and a return from the trash each rewrite the document, in the subscriber's own
task, since reading a blob and extracting its text is slow.

Trashing needs no subscriber - the row and its document both stay, and the
access querysets already hide a trashed file from search. Hard deletion is
handled by the pre_delete receiver in models.py, which still has a resolvable
row. Registered as a processor too, outside the upload pipeline (the
subscriber already follows the write, and renames as well): the hourly
catch-up indexes whatever that path missed.
"""

from __future__ import annotations

from workspace.core.events import on_event
from workspace.files.events import (
    FileCreated,
    FileRenamed,
    FileRestored,
    FileUpdated,
)
from workspace.files.services.events import overtaken
from workspace.files.services.processors import register_processor
from workspace.files.services.search_index import (
    index_file,
    index_node,
    pending_search_qs,
)


@on_event(FileCreated.type, FileUpdated.type, FileRenamed.type, FileRestored.type)
def index_on_event(event):
    """Write the search document of the file *event* is about."""
    if overtaken(event):
        return
    # A copy announces one creation, for the root of what it copied; every
    # other change leaves the names and contents below it as they were.
    index_node(
        event["data"]["uuid"], include_descendants=event["type"] == FileCreated.type
    )


register_processor("search_index", pending=pending_search_qs, process=index_file)
