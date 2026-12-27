from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import serializers

from workspace.common.serializers import (
    ApiModelSerializer,
    CallerOrIdField,
    InstantField,
    MultilineField,
    SummaryField,
    UuidListSerializer,
    ValuesField,
)

TOKYO = ZoneInfo("Asia/Tokyo")
NOON_UTC = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


class MultilineFieldTests(SimpleTestCase):
    def test_crlf_is_read_as_lf_before_the_length_is_checked(self):
        field = MultilineField(max_length=3)
        self.assertEqual(field.run_validation("a\r\nb"), "a\nb")
        with self.assertRaises(serializers.ValidationError):
            field.run_validation("a\r\nbc")

    def test_other_text_is_left_as_it_is(self):
        self.assertEqual(MultilineField().run_validation("a\nb\\r\\n"), "a\nb\\r\\n")


class InstantFieldTests(SimpleTestCase):
    def test_an_instant_is_written_in_utc_whatever_zone_is_active(self):
        """East of UTC, DRF's own field writes the same instant as 21:00+09:00."""
        with timezone.override(TOKYO):
            self.assertEqual(
                InstantField().to_representation(NOON_UTC), "2026-12-05T12:00:00Z"
            )
            self.assertEqual(
                serializers.DateTimeField().to_representation(NOON_UTC),
                "2026-12-05T21:00:00+09:00",
            )

    def test_a_value_carrying_another_offset_is_converted(self):
        self.assertEqual(
            InstantField().to_representation(NOON_UTC.astimezone(TOKYO)),
            "2026-12-05T12:00:00Z",
        )

    def test_a_value_sent_without_an_offset_is_read_in_the_callers_zone(self):
        with timezone.override(TOKYO):
            read = InstantField().to_internal_value("2026-12-05T21:00:00")
        self.assertEqual(read, NOON_UTC)


class ApiModelSerializerTests(SimpleTestCase):
    def test_datetime_columns_are_instants(self):
        class _Serializer(ApiModelSerializer):
            class Meta:
                model = LogEntry
                fields = ["action_time", "object_repr"]

        fields = _Serializer().fields
        self.assertIsInstance(fields["action_time"], InstantField)
        self.assertNotIsInstance(fields["object_repr"], InstantField)


class _TypeSummary(serializers.Serializer):
    id = serializers.IntegerField()
    model = serializers.CharField()


class _PermissionSummary(serializers.Serializer):
    id = serializers.IntegerField()
    codename = serializers.CharField()


def _auth_only(queryset, context):
    return queryset.filter(app_label=context.get("app", "auth"))


class _PermissionSerializer(serializers.ModelSerializer):
    content_type = SummaryField(
        _TypeSummary, queryset=ContentType.objects.all(), narrow=_auth_only
    )

    class Meta:
        model = Permission
        fields = ["name", "codename", "content_type"]


class _GroupSerializer(serializers.ModelSerializer):
    permissions = SummaryField(
        _PermissionSummary,
        queryset=Permission.objects.all(),
        narrow=lambda queryset, context: queryset.filter(codename__endswith="_group"),
        many=True,
    )

    class Meta:
        model = Group
        fields = ["name", "permissions"]


class _TypeSummaryReadingTheContext(_TypeSummary):
    app = serializers.SerializerMethodField()

    def get_app(self, content_type):
        return self.context.get("app")


class _PermissionWithContextSerializer(serializers.ModelSerializer):
    content_type = SummaryField(_TypeSummaryReadingTheContext, read_only=True)

    class Meta:
        model = Permission
        fields = ["codename", "content_type"]


def _counting(summary, built):
    """*summary*, appending to *built* each time a serializer of it is built."""

    class Counted(summary):
        def __init__(self, *args, **kwargs):
            built.append(self)
            super().__init__(*args, **kwargs)

    return Counted


class SummaryFieldTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group_type = ContentType.objects.get_for_model(Group)
        cls.foreign_type = ContentType.objects.get_for_model(ContentType)
        cls.permission = Permission.objects.get(codename="add_group")

    def test_a_relation_reads_as_its_small_object(self):
        data = _PermissionSerializer(self.permission).data
        self.assertEqual(
            data["content_type"], {"id": self.group_type.pk, "model": "group"}
        )

    def test_a_relation_is_written_by_its_identifier(self):
        serializer = _PermissionSerializer(
            self.permission, data={"content_type": self.group_type.pk}, partial=True
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["content_type"], self.group_type)

    def test_a_row_outside_what_the_caller_may_name_answers_like_an_unknown_one(self):
        def refusal(pk):
            serializer = _PermissionSerializer(
                self.permission, data={"content_type": pk}, partial=True
            )
            self.assertFalse(serializer.is_valid())
            return str(serializer.errors["content_type"][0]).replace(str(pk), "<pk>")

        self.assertEqual(refusal(self.foreign_type.pk), refusal(987654))

    def test_what_may_be_named_follows_the_context(self):
        serializer = _PermissionSerializer(
            self.permission,
            data={"content_type": self.foreign_type.pk},
            partial=True,
            context={"app": "contenttypes"},
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_a_to_many_relation_reads_and_writes_lists(self):
        group = Group.objects.create(name="editors")
        group.permissions.add(self.permission)
        self.assertEqual(
            _GroupSerializer(group).data["permissions"],
            [{"id": self.permission.pk, "codename": "add_group"}],
        )
        other = Permission.objects.get(codename="change_group")
        writing = _GroupSerializer(
            group, data={"permissions": [other.pk]}, partial=True
        )
        self.assertTrue(writing.is_valid(), writing.errors)
        self.assertEqual(writing.validated_data["permissions"], [other])
        outside = Permission.objects.get(codename="add_permission")
        refused = _GroupSerializer(
            group, data={"permissions": [outside.pk]}, partial=True
        )
        self.assertFalse(refused.is_valid())

    def test_each_row_of_a_list_reads_its_own_small_object(self):
        permissions = list(
            Permission.objects.filter(
                content_type__in=[self.group_type, self.foreign_type]
            ).order_by("codename")
        )
        data = _PermissionSerializer(permissions, many=True).data
        self.assertEqual(
            [row["content_type"] for row in data],
            [
                {
                    "id": permission.content_type_id,
                    "model": permission.content_type.model,
                }
                for permission in permissions
            ],
        )
        self.assertEqual(
            {row["content_type"]["model"] for row in data}, {"group", "contenttype"}
        )

    def test_the_small_object_is_read_with_the_serializers_context(self):
        permissions = Permission.objects.filter(content_type=self.group_type)
        data = _PermissionWithContextSerializer(
            permissions, many=True, context={"app": "auth"}
        ).data
        self.assertEqual({row["content_type"]["app"] for row in data}, {"auth"})

    def test_a_list_builds_each_summary_serializer_once(self):
        """Building a serializer copies every field it declares: built for each
        row, the summary costs a list more than reading its rows."""
        built = []

        class Permissions(serializers.ModelSerializer):
            content_type = SummaryField(_counting(_TypeSummary, built), read_only=True)

            class Meta:
                model = Permission
                fields = ["codename", "content_type"]

        class Groups(serializers.ModelSerializer):
            permissions = SummaryField(
                _counting(_PermissionSummary, built), read_only=True, many=True
            )

            class Meta:
                model = Group
                fields = ["name", "permissions"]

        rows = Permissions(Permission.objects.order_by("pk")[:6], many=True).data
        self.assertEqual((len(rows), len(built)), (6, 1))

        built.clear()
        for name in ("editors", "readers", "owners"):
            Group.objects.create(name=name).permissions.set(
                Permission.objects.filter(content_type=self.group_type)
            )
        rows = Groups(Group.objects.order_by("name"), many=True).data
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[0]["permissions"]), 4)
        self.assertEqual(len(built), 1)

    def test_a_writable_relation_must_say_what_may_be_named(self):
        with self.assertRaises(AssertionError):
            SummaryField(_TypeSummary, queryset=ContentType.objects.all())
        SummaryField(_TypeSummary, read_only=True)

    def test_the_choices_of_a_form_are_keyed_by_identifier(self):
        field = _PermissionSerializer().fields["content_type"]
        self.assertIn(str(self.group_type.pk), field.get_choices())
        self.assertNotIn(str(self.foreign_type.pk), field.get_choices())


class _GroupPermission(serializers.PrimaryKeyRelatedField):
    """What DRF does on its own: one lookup per identifier."""

    def get_queryset(self):
        return super().get_queryset().filter(codename__endswith="_group")


class _PerIdGroupSerializer(serializers.ModelSerializer):
    permissions = _GroupPermission(queryset=Permission.objects.all(), many=True)

    class Meta:
        model = Group
        fields = ["name", "permissions"]


class _NonEmptyGroupSerializer(serializers.Serializer):
    permissions = SummaryField(
        _PermissionSummary,
        queryset=Permission.objects.all(),
        narrow=lambda queryset, context: queryset,
        many=True,
        allow_empty=False,
    )


class _PerIdNonEmptyGroupSerializer(serializers.Serializer):
    permissions = serializers.PrimaryKeyRelatedField(
        queryset=Permission.objects.all(), many=True, allow_empty=False
    )


class ToManyRelationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group_permissions = list(
            Permission.objects.filter(codename__endswith="_group").order_by("pk")
        )
        cls.outside = Permission.objects.get(codename="add_permission")

    def _queries(self, serializer_class, data):
        serializer = serializer_class(data=data)
        with CaptureQueriesContext(connection) as ctx:
            self.assertTrue(serializer.is_valid(), serializer.errors)
        return len(ctx.captured_queries)

    def test_a_list_of_identifiers_costs_the_same_whatever_its_length(self):
        pks = [permission.pk for permission in self.group_permissions]
        self.assertGreaterEqual(len(pks), 4)
        two = self._queries(_GroupSerializer, {"name": "a", "permissions": pks[:2]})
        four = self._queries(_GroupSerializer, {"name": "b", "permissions": pks[:4]})
        self.assertEqual(two, four)

    def _answers(self, serializer_class, permissions):
        serializer = serializer_class(data={"name": "g", "permissions": permissions})
        if serializer.is_valid():
            return [
                permission.pk for permission in serializer.validated_data["permissions"]
            ]
        return serializer.errors

    def test_a_list_answers_what_a_lookup_per_identifier_answers(self):
        first, second = (permission.pk for permission in self.group_permissions[:2])
        cases = [
            [],
            [second, first],
            [first, first],
            [str(first), float(second)],
            [first, 987654],
            [self.outside.pk],
            [first, "abc", 987654],
            [987654, "abc"],
            [True],
            [None],
            [""],
            [{"id": first}],
            [[first]],
            [2**70],
            [True, float("inf")],
            ["abc", float("inf")],
            "not a list",
            5,
            {"id": first},
        ]
        for permissions in cases:
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    self._answers(_GroupSerializer, permissions),
                    self._answers(_PerIdGroupSerializer, permissions),
                )

    def test_a_float_no_integer_holds_is_refused_as_a_wrong_type(self):
        # JSON's 1e309 parses to infinity; a lookup per identifier crashes on it.
        self.assertEqual(
            self._answers(_GroupSerializer, [float("inf")]),
            {"permissions": ["Incorrect type. Expected pk value, received float."]},
        )

    def test_an_empty_list_is_refused_where_the_field_says_so(self):
        for permissions in ([], [self.outside.pk], [987654]):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    self._answers(_NonEmptyGroupSerializer, permissions),
                    self._answers(_PerIdNonEmptyGroupSerializer, permissions),
                )

    def test_a_list_left_out_is_required_unless_the_field_says_otherwise(self):
        serializer = _GroupSerializer(data={"name": "g"})
        self.assertFalse(serializer.is_valid())
        reference = _PerIdGroupSerializer(data={"name": "g"})
        reference.is_valid()
        self.assertEqual(serializer.errors, reference.errors)


class UuidListSerializerTests(SimpleTestCase):
    def _errors(self, uuids):
        serializer = UuidListSerializer(data={"uuids": uuids})
        serializer.is_valid()
        return serializer.errors

    def test_a_list_of_distinct_uuids_is_accepted(self):
        uuids = ["0193a5b0-0000-7000-8000-000000000001"]
        self.assertEqual(self._errors(uuids), {})

    def test_an_empty_repeated_or_oversized_list_is_refused(self):
        one = "0193a5b0-0000-7000-8000-000000000001"
        for uuids in ([], [one, one], ["nope"], [one] * 1001, "x"):
            with self.subTest(uuids=str(uuids)[:40]):
                self.assertEqual(list(self._errors(uuids)), ["uuids"])


class _Query(serializers.Serializer):
    kind = ValuesField(
        child=serializers.ChoiceField(choices=("a", "b", "c")), required=False
    )
    size = ValuesField(child=serializers.IntegerField(), required=False)
    user = CallerOrIdField(required=False)


class _Caller:
    pk = 7


class _Request:
    user = _Caller()


class QueryFieldTests(SimpleTestCase):
    def _read(self, query_string):
        from django.http import QueryDict

        asked = _Query(data=QueryDict(query_string), context={"request": _Request()})
        return asked, asked.is_valid()

    def test_values_are_read_repeated_or_separated_by_commas(self):
        for query_string in (
            "kind=a&kind=b",
            "kind=a,b",
            "kind=a&kind=b,a",
            "kind=a, b",
        ):
            with self.subTest(query_string=query_string):
                asked, valid = self._read(query_string)
                self.assertTrue(valid, asked.errors)
                self.assertEqual(set(asked.validated_data["kind"]), {"a", "b"})

    def test_each_value_is_read_by_the_child(self):
        asked, valid = self._read("size=3,12")
        self.assertTrue(valid, asked.errors)
        self.assertEqual(asked.validated_data["size"], [3, 12])

    def test_one_value_the_child_refuses_refuses_the_parameter(self):
        for query_string in ("kind=a,z", "size=3,many"):
            with self.subTest(query_string=query_string):
                asked, valid = self._read(query_string)
                self.assertFalse(valid)
                self.assertEqual(list(asked.errors), [query_string.split("=")[0]])

    def test_a_parameter_left_out_or_empty_holds_no_value(self):
        asked, valid = self._read("")
        self.assertTrue(valid)
        self.assertNotIn("kind", asked.validated_data)
        asked, valid = self._read("kind=")
        self.assertTrue(valid)
        self.assertEqual(asked.validated_data["kind"], [])

    def test_the_word_me_names_the_caller(self):
        asked, valid = self._read("user=me")
        self.assertTrue(valid, asked.errors)
        self.assertEqual(asked.validated_data["user"], 7)
        asked, valid = self._read("user=12")
        self.assertEqual(asked.validated_data["user"], 12)

    def test_another_word_is_not_a_user(self):
        asked, valid = self._read("user=him")
        self.assertFalse(valid)
        self.assertEqual(list(asked.errors), ["user"])
