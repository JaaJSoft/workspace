"""An identifier the API cannot resolve is refused in words a person reads."""

import uuid

from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import translation
from rest_framework import serializers

from workspace.common.serializers import SummaryField
from workspace.common.views import unknown_rows

READABLE = "This item does not exist or is out of your reach."


class _TypeSummary(serializers.Serializer):
    id = serializers.IntegerField()


class _Narrowed(serializers.Serializer):
    content_type = SummaryField(
        _TypeSummary,
        queryset=ContentType.objects.all(),
        narrow=lambda queryset, context: queryset.none(),
    )


class _LogEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = LogEntry
        fields = ["content_type"]


class RelationRefusalTests(TestCase):
    def setUp(self):
        self.content_type = ContentType.objects.first()

    def _refusal(self, serializer):
        self.assertFalse(serializer.is_valid())
        return [str(message) for message in serializer.errors["content_type"]]

    def test_an_unknown_identifier_reads_as_a_sentence(self):
        serializer = _Narrowed(data={"content_type": 987654})

        self.assertEqual(self._refusal(serializer), [READABLE])

    def test_one_out_of_reach_reads_the_same(self):
        hidden = _Narrowed(data={"content_type": self.content_type.pk})
        unknown = _Narrowed(data={"content_type": 987654})

        self.assertEqual(self._refusal(hidden), self._refusal(unknown))

    def test_a_relation_built_from_a_foreign_key_too(self):
        serializer = _LogEntrySerializer(data={"content_type": 987654})

        self.assertEqual(self._refusal(serializer), [READABLE])

    def test_it_is_worded_in_the_reader_s_language(self):
        with translation.override("fr"):
            serializer = _Narrowed(data={"content_type": 987654})

            self.assertEqual(
                self._refusal(serializer),
                ["Cet élément n'existe pas ou ne vous est pas accessible."],
            )


class UnknownRowsTests(TestCase):
    def test_each_row_refused_is_named_in_a_sentence(self):
        gone = uuid.uuid4()

        refusal = unknown_rows([gone])

        self.assertEqual(
            [str(message) for message in refusal.detail["uuids"]],
            [f"Item {gone} does not exist or is out of your reach."],
        )
