"""What a batch may do to a selection: the actions every one of its nodes takes.

The registry decides node by node (``workspace/files/actions``). A selection
too long for a page to hold - a listing named by its query - is read here
instead, a slice at a time, and the walk ends with the first node that leaves
no action standing.
"""

from itertools import batched

from workspace.files.actions import ActionRegistry

from ..queries import trash_permissions_bulk
from ..sensitivity import with_sensitivity
from .marks import with_marks
from .scanning.policy import with_scan

_SLICE = 2000


def shared_actions(user, nodes, *, expected=None):
    """The bulk actions the registry offers *user* on every node of *nodes*,
    a queryset that may hold trashed nodes; none for an empty selection, or
    for one holding fewer nodes than *expected*.

    A toggle is serialized on a node lacking its mark when there is one, so
    its label and its state say what the action does to the selection: it
    adds to the favorites until every node is one.
    """
    from workspace.notes.services.journal import journal_folder_id

    offered = [action for action in ActionRegistry.all() if action.supports_bulk]
    journal_folder = journal_folder_id(user)
    shown = {}
    settled = set()
    seen = 0
    marked = with_marks(with_scan(with_sensitivity(nodes)), user)
    for nodes_slice in batched(
        marked.iterator(chunk_size=_SLICE), _SLICE, strict=False
    ):
        permissions = trash_permissions_bulk(user, nodes_slice)
        for node in nodes_slice:
            seen += 1
            offered = [
                action
                for action in offered
                if ActionRegistry.applies_to(action, node)
                and action.is_available(
                    user,
                    node,
                    permission=permissions[node.pk],
                    journal_folder=journal_folder,
                )
            ]
            if not offered:
                return []
            for action in offered:
                if action.id in settled:
                    continue
                payload = action.serialize(node)
                state = payload.setdefault("state", {})
                if all(state.values()):
                    shown.setdefault(action.id, payload)
                else:
                    shown[action.id] = payload
                if not state or not all(state.values()):
                    settled.add(action.id)
    if not seen or (expected is not None and seen != expected):
        return []
    return [shown[action.id] for action in offered]
