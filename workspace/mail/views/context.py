"""What the views of the module share."""

from workspace.common.views import save_or_not_found


def write_columns(row, values):
    """Write validated *values* on *row*: the columns they name and no other.

    A row deleted meanwhile answers 404.
    """
    if not values:
        return row
    for field, value in values.items():
        setattr(row, field, value)
    save_or_not_found(row, [*values, "updated_at"])
    return row
