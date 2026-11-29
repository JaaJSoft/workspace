from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import ApiModelSerializer
from workspace.files.models import File

from .services.journal import JOURNAL_ENTRY_SUFFIX


class JournalEntrySerializer(ApiModelSerializer):
    """A day of the journal: the note named after it."""

    date = serializers.SerializerMethodField()

    class Meta:
        model = File
        fields = ["uuid", "name", "date"]
        read_only_fields = fields

    @extend_schema_field(OpenApiTypes.DATE)
    def get_date(self, obj):
        return obj.name.removesuffix(JOURNAL_ENTRY_SUFFIX)
