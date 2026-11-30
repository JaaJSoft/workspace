"""The body of a request that copies something into the caller's files: an
attachment of a chat message, of a mail."""

from rest_framework import serializers


class SaveToFilesSerializer(serializers.Serializer):
    folder = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The folder to save into; the root of the caller's files without it.",
    )
