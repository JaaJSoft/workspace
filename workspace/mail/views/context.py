"""What the views of the module share."""


def write_columns(row, values):
    """Write validated *values* on *row*: the columns they name and no other."""
    if not values:
        return row
    for field, value in values.items():
        setattr(row, field, value)
    row.save(update_fields=[*values, "updated_at"])
    return row
