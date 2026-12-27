"""What every serializer of the API is built from."""

import math
from datetime import UTC
from functools import cached_property

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connections, models
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from drf_spectacular.extensions import OpenApiSerializerFieldExtension
from drf_spectacular.plumbing import build_array_type, build_basic_type
from drf_spectacular.types import OpenApiTypes
from rest_framework import serializers
from rest_framework.fields import empty
from rest_framework.relations import MANY_RELATION_KWARGS, ManyRelatedField

from .filters import ME
from .services.image import SOURCE_TYPES


class InstantField(serializers.DateTimeField):
    """An instant, written in UTC with a ``Z`` whoever asks.

    DRF's own field writes it in the active zone, which is the caller's in a
    session request and UTC for a token: the same row would read differently
    from the page and from a script. Reading is unchanged, so a value sent
    without an offset is still taken in the caller's zone.
    """

    def to_representation(self, value):
        if isinstance(value, str):
            return value
        if timezone.is_naive(value):
            value = timezone.make_aware(value, UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class MultilineField(serializers.CharField):
    """A text of several lines, read with LF line endings.

    A browser's multipart encoding writes every line break of a text field as
    CRLF. Read before the validators run, so ``max_length`` counts the
    characters the person typed.
    """

    def to_internal_value(self, data):
        return super().to_internal_value(data).replace("\r\n", "\n")


# No docstring: the schema would print it as the description of every resource.
class ApiModelSerializer(serializers.ModelSerializer):
    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        models.DateTimeField: InstantField,
    }


class _OneQueryManyRelatedField(ManyRelatedField):
    def to_internal_value(self, data):
        if isinstance(data, str) or not hasattr(data, "__iter__"):
            self.fail("not_a_list", input_type=type(data).__name__)
        if not self.allow_empty and len(data) == 0:
            self.fail("empty")
        return self.child_relation.to_internal_values(data)


# A relation refuses an identifier it cannot resolve in the same words whether
# the row does not exist or the caller cannot reach it: telling the two apart
# would confirm that someone else's row exists.
UNREACHABLE = gettext_lazy("This item does not exist or is out of your reach.")
UNREACHABLE_ROW = gettext_lazy("Item %(uuid)s does not exist or is out of your reach.")


def unreachable(field=None):
    """The refusal of an identifier the caller cannot resolve, said under the
    *field* of the body that named it, or of the value being validated."""
    return serializers.ValidationError(
        UNREACHABLE if field is None else {field: [UNREACHABLE]}
    )


def bind_relation_messages():
    """Give every primary key relation of the API the readable refusal, in
    place of DRF's ``Invalid pk "<value>" - object does not exist.``.

    Bound once when ``common`` loads, on the class itself: each serializer
    builds its fields again per instance, so every relation picks it up,
    the ones ``ModelSerializer`` builds for a foreign key included.
    """
    serializers.PrimaryKeyRelatedField.default_error_messages["does_not_exist"] = (
        UNREACHABLE
    )


class ManyInOneQuery:
    """Mixin of a ``PrimaryKeyRelatedField``: with ``many=True``, the list of
    identifiers is resolved in one query where DRF runs one per identifier.

    The answer is DRF's: the rows in the order sent, a repeated identifier
    repeated, and the error of the first identifier refused.
    """

    @classmethod
    def many_init(cls, *args, **kwargs):
        list_kwargs = {
            key: value for key, value in kwargs.items() if key in MANY_RELATION_KWARGS
        }
        return _OneQueryManyRelatedField(
            child_relation=cls(*args, **kwargs), **list_kwargs
        )

    def to_internal_values(self, data):
        if not data:
            return []
        queryset = self.get_queryset()
        key_field = queryset.model._meta.pk
        lookups = []
        for item in data:
            try:
                lookups.append(self._lookup(item, key_field))
            except (serializers.ValidationError, DjangoValidationError) as error:
                lookups.append(error)
        keys = {
            lookup[1]
            for lookup in lookups
            if not isinstance(lookup, Exception) and lookup[1] is not None
        }
        keys = _storable(keys, key_field, connections[queryset.db])
        rows = {row.pk: row for row in queryset.filter(pk__in=keys)} if keys else {}
        resolved = []
        for lookup in lookups:
            if isinstance(lookup, Exception):
                raise lookup
            item, key = lookup
            if key not in rows:
                self.fail("does_not_exist", pk_value=item)
            resolved.append(rows[key])
        return resolved

    def _lookup(self, item, key_field):
        """The item and the key ``queryset.get(pk=item)`` would look for,
        refused as that lookup refuses it."""
        if self.pk_field is not None:
            item = self.pk_field.to_internal_value(item)
        key = _prep_key(key_field, item)
        if key is _INCORRECT_TYPE:
            self.fail("incorrect_type", data_type=type(item).__name__)
        return item, key


_INCORRECT_TYPE = object()


def _prep_key(key_field, item):
    """*item* as the key column holds it, or ``_INCORRECT_TYPE`` when the
    column cannot hold that type."""
    if isinstance(item, bool):
        return _INCORRECT_TYPE
    try:
        return key_field.get_prep_value(item)
    except TypeError, ValueError, OverflowError:
        return _INCORRECT_TYPE


def _storable(keys, key_field, connection):
    """The keys the column can hold. Django's exact lookup answers no row for
    an integer out of range, where SQLite refuses an ``IN`` holding one."""
    if not isinstance(key_field, models.IntegerField):
        return keys
    low, high = connection.ops.integer_field_range(key_field.get_internal_type())
    return {
        key
        for key in keys
        if (low is None or key >= low) and (high is None or key <= high)
    }


class SummaryField(ManyInOneQuery, serializers.PrimaryKeyRelatedField):
    """A relation: a small object when read, its identifier when written.

    *summary* is the serializer of the small object - the identifier plus
    what displaying the row takes - so a client lists tasks without a request
    per status, and still writes ``"status": "<uuid>"`` under the same name.

    A writable one says which rows the caller may name: *narrow* takes the
    queryset and the serializer's context and answers the reachable part of
    it (the statuses of the project at hand, the users one may assign). An
    identifier outside it is refused with the message an unknown one gets.
    It is asked for rather than left to the serializer because forgetting it
    lets a caller attach a row of someone else's project.
    """

    def __init__(self, summary, *, narrow=None, **kwargs):
        assert narrow is not None or kwargs.get("read_only"), (
            "A writable SummaryField says which rows the caller may name: pass narrow=."
        )
        self.summary = summary
        self.narrow = narrow
        super().__init__(**kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        if queryset is None or self.narrow is None:
            return queryset
        return self.narrow(queryset, self.context)

    def use_pk_only_optimization(self):
        return False

    def to_representation(self, value):
        return self._summary_serializer.to_representation(value)

    @cached_property
    def _summary_serializer(self):
        """The summary serializer, built once for every row this field reads.

        Building a serializer copies every field it declares, and a list reads
        this field once per row, once per related object for a to-many one:
        built on each read, that copying costs a page more than its rows do.
        """
        return self.summary(context=self.context)

    def get_choices(self, cutoff=None):
        # The base keys the choices by to_representation(), a dict here.
        queryset = self.get_queryset()
        if queryset is None:
            return {}
        if cutoff is not None:
            queryset = queryset[:cutoff]
        return {str(item.pk): self.display_value(item) for item in queryset}


class SummaryFieldSchema(OpenApiSerializerFieldExtension):
    target_class = SummaryField

    def map_serializer_field(self, auto_schema, direction):
        # A read-only one has no queryset, and is the small object in a
        # request body too: the schema lists it there, marked read-only.
        if direction == "response" or self.target.read_only:
            return auto_schema.resolve_serializer(self.target.summary, direction).ref
        key = self.target.queryset.model._meta.pk
        is_uuid = isinstance(key, models.UUIDField)
        return build_basic_type(OpenApiTypes.UUID if is_uuid else OpenApiTypes.INT)


class ValuesField(serializers.Field):
    """A query parameter taking several values, repeated (``type=a&type=b``)
    or separated by commas (``type=a,b``): what ``MultiValueFilter`` reads
    for a ``FilterSet``, for a view whose list is no queryset. *child* reads
    each value; an empty parameter is no value at all.
    """

    def __init__(self, *, child, **kwargs):
        self.child = child
        super().__init__(**kwargs)

    def get_value(self, dictionary):
        if self.field_name not in dictionary:
            return empty
        if hasattr(dictionary, "getlist"):
            return dictionary.getlist(self.field_name)
        return dictionary[self.field_name]

    def to_internal_value(self, data):
        chunks = data if isinstance(data, list | tuple) else [data]
        parts = (part.strip() for chunk in chunks for part in str(chunk).split(","))
        return [self.child.run_validation(part) for part in parts if part]

    def to_representation(self, value):
        return [self.child.to_representation(item) for item in value]


class ValuesFieldSchema(OpenApiSerializerFieldExtension):
    target_class = ValuesField

    def map_serializer_field(self, auto_schema, direction):
        return build_array_type(
            auto_schema._map_serializer_field(self.target.child, direction)
        )


class CallerOrIdField(serializers.IntegerField):
    """A query parameter naming one user: an id, or ``me`` for the caller."""

    def to_internal_value(self, data):
        if data == ME:
            return self.context["request"].user.pk
        return super().to_internal_value(data)


# ``{"uuids": [...]}``: the rows a request is about, each named once. Capped
# at a thousand: a longer list is a job of its own, and SQLite binds one
# parameter per row a lot write touches. No docstring: the schema would print
# it as the description of every request built on it.
class UuidListSerializer(serializers.Serializer):
    uuids = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False, max_length=1000
    )

    def validate_uuids(self, uuids):
        if len(set(uuids)) != len(uuids):
            raise serializers.ValidationError(_("The same uuid is listed twice."))
        return uuids


def named_one_way(serializer, attrs, rows="uuids"):
    """Refuse a body that names its rows twice or not at all: one by one
    under *rows*, or all at once by the ``query`` that lists them."""
    if "query" in attrs:
        if rows in attrs:
            raise serializers.ValidationError(
                {"query": [_("Name the rows one by one or by a query, not both.")]}
            )
    elif rows not in attrs:
        required = serializer.fields[rows].error_messages["required"]
        raise serializers.ValidationError({rows: [required]})


# The rows a request acts on, named one by one or by the query that lists
# them. A subclass declares ``query``, not required, with the serializer of
# its module's listing: a selection no page holds whole (every row of a long
# list) is said in one object, and the server reads the rows itself. No
# docstring, for the reason UuidListSerializer has none.
class UuidsOrQuerySerializer(UuidListSerializer):
    uuids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
        max_length=1000,
        required=False,
    )

    def validate(self, attrs):
        named_one_way(self, attrs)
        return attrs


AVATAR_MAX_SIZE = 10 * 1024 * 1024


class AvatarUploadSerializer(serializers.Serializer):
    """An avatar to set: the image, and the square of it to keep, in its own
    pixels."""

    file = serializers.FileField(
        help_text="A JPEG, PNG, WebP or GIF image, 10 MB at most."
    )
    crop_x = serializers.FloatField(required=False, default=0)
    crop_y = serializers.FloatField(required=False, default=0)
    crop_w = serializers.FloatField()
    crop_h = serializers.FloatField()

    def validate_file(self, image):
        if image.content_type not in SOURCE_TYPES:
            raise serializers.ValidationError(
                _("Unsupported image type. Use JPEG, PNG, WebP, or GIF.")
            )
        if image.size > AVATAR_MAX_SIZE:
            raise serializers.ValidationError(
                _("Image too large. Maximum size is 10 MB.")
            )
        return image

    def validate(self, attrs):
        # Each side is named for itself: a client that sent one bad number
        # learns which.
        refused = {}
        for key in ("crop_x", "crop_y", "crop_w", "crop_h"):
            positive = attrs[key] > 0 or key in ("crop_x", "crop_y")
            if not math.isfinite(attrs[key]) or not positive:
                refused[key] = [_("Invalid crop coordinates.")]
        if refused:
            raise serializers.ValidationError(refused)
        return attrs


class ActionSerializer(serializers.Serializer):
    """One action a client may offer on a row, as an action registry lists it."""

    id = serializers.CharField()
    label = serializers.CharField()
    icon = serializers.CharField()
    category = serializers.CharField()
    css_class = serializers.CharField(allow_blank=True)
    bulk = serializers.BooleanField()
