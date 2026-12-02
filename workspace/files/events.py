"""The events the files module announces."""

from rest_framework import serializers

from workspace.core.events import ActorField, Event

from .queries import users_reaching


class _AboutAFile(Event):
    """Told to everyone who can reach the file."""

    @staticmethod
    def recipients(file, context):
        return users_reaching(file)


class _AboutPartOfAFile(_AboutAFile):
    """About something with no identifier of its own: it names its file."""

    file = serializers.UUIDField(source="uuid")
    actor = ActorField()


class FileCreated(_AboutAFile):
    type = "files.file.created"

    uuid = serializers.UUIDField()
    actor = ActorField()


class FileUpdated(_AboutAFile):
    type = "files.file.updated"
    # The page that saved must not reload what it holds.
    skip_actor = True

    uuid = serializers.UUIDField()
    actor = ActorField()


class LockReleased(_AboutPartOfAFile):
    type = "files.lock.released"
    # The page that let go of the lock would take it again.
    skip_actor = True


class PreviewGenerated(_AboutPartOfAFile):
    type = "files.preview.generated"


class ProcessingSettled(_AboutPartOfAFile):
    type = "files.processing.settled"


class OperationProgressed(Event):
    """Where a long operation stands, for the open pages of whoever runs it.

    Errors are left out: their wording depends on the reader's language,
    which only a request knows.
    """

    type = "files.operation.progressed"
    supersedes = "uuid"

    uuid = serializers.UUIDField(source="pk")
    kind = serializers.CharField()
    status = serializers.CharField()
    total = serializers.IntegerField()
    processed = serializers.IntegerField()
    bytes_total = serializers.IntegerField()
    bytes_done = serializers.IntegerField()
    counts = serializers.JSONField()

    @staticmethod
    def recipients(operation, context):
        return [operation.owner_id]
