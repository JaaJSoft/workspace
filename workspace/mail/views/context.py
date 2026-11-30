"""What the views of the module share."""

from rest_framework import serializers


def unknown(value, field=None):
    """The refusal of *value* in the words an identifier naming nothing gets:
    one out of the caller's reach reads like one that does not exist. A view
    names the *field* of the body it came in."""
    message = serializers.PrimaryKeyRelatedField.default_error_messages[
        "does_not_exist"
    ].format(pk_value=value)
    return serializers.ValidationError(message if field is None else {field: [message]})


def write_columns(row, values):
    """Write validated *values* on *row*: the columns they name and no other."""
    if not values:
        return row
    for field, value in values.items():
        setattr(row, field, value)
    row.save(update_fields=[*values, "updated_at"])
    return row
