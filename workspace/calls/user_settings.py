"""The calls module's user settings."""

from rest_framework import serializers


class CallsSettings(serializers.Serializer):
    sounds = serializers.BooleanField()
