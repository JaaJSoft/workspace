"""Writing what a request changed on a row."""

from workspace.common.views import save_or_not_found


def write_columns(row, changes, *, also=()):
    """Assign *changes* to *row* and write only those columns.

    A bare ``save()`` republishes every column as loaded when the request
    began - a state transition or a stamp another writer landed meanwhile
    would be reverted. *also* names columns the model maintains itself
    (``auto_now``). A row deleted meanwhile answers 404.
    """
    for attr, value in changes.items():
        setattr(row, attr, value)
    columns = [*changes, *also]
    if columns:
        save_or_not_found(row, columns)
    return row
