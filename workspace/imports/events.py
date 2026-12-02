"""The events the imports module announces."""

from rest_framework import serializers

from workspace.core.events import Event


class JobProgressed(Event):
    """A job moved, for the open pages of whoever runs it.

    The page reads the job itself from the API: this only says which one,
    and what it is working on (``current``, handed to ``emit()``).
    """

    type = "imports.job.progressed"
    supersedes = "uuid"

    uuid = serializers.UUIDField(source="pk")
    status = serializers.CharField()
    current = serializers.SerializerMethodField()
    error = serializers.CharField()

    def get_current(self, job) -> str:
        return self.context.get("current", "")

    @staticmethod
    def recipients(job, context):
        return [job.connection.owner_id]
