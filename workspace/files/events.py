"""The events the files module announces."""

from rest_framework import serializers

from workspace.common.serializers import InstantField
from workspace.core.events import ActorField, Event

from .queries import users_reaching


class _AboutAFile(Event):
    """Told to everyone who can reach the file.

    Less those who reach ``apart_from``, a folder above it handed to
    ``emit()``: its own event speaks for the file to them.
    """

    @staticmethod
    def recipients(file, context):
        reaching = users_reaching(file)
        folder = context.get("apart_from")
        return reaching - users_reaching(folder) if folder is not None else reaching


class _AboutPartOfAFile(_AboutAFile):
    """About something with no identifier of its own: it names its file."""

    file = serializers.UUIDField(source="uuid")
    actor = ActorField()


class _AboutTheFileItself(_AboutAFile):
    uuid = serializers.UUIDField()
    actor = ActorField()


class FileCreated(_AboutTheFileItself):
    """A file, a folder or a shortcut exists, a copy included."""

    type = "files.file.created"


class FileUpdated(_AboutTheFileItself):
    """Its content was replaced."""

    type = "files.file.updated"
    # The page that saved must not reload what it holds.
    skip_actor = True

    # When the write landed (``saved_at``, handed to ``emit()``): a reader
    # running late tells by it that a later write came after.
    saved_at = serializers.SerializerMethodField()

    def get_saved_at(self, file) -> str | None:
        saved_at = self.context.get("saved_at")
        return None if saved_at is None else InstantField().to_representation(saved_at)

    # The content hash of the bytes this content was converted from (the same
    # content in another format), else null: what was derived from that
    # content still holds.
    converted_from = serializers.SerializerMethodField()

    def get_converted_from(self, file) -> str | None:
        return self.context.get("converted_from")

    # The content hash the write stored: which bytes this event is about,
    # whatever the file holds by the time it is read.
    content_hash = serializers.SerializerMethodField()

    def get_content_hash(self, file) -> str | None:
        return self.context.get("content_hash")


class FileRenamed(_AboutTheFileItself):
    type = "files.file.renamed"


class FileMoved(_AboutTheFileItself):
    """Moved to another folder; a folder speaks for all it holds."""

    type = "files.file.moved"


class FileTrashed(_AboutTheFileItself):
    """Moved to the trash. A folder speaks for all it holds to who reaches
    it; who reaches a file in it and not the folder is told of that file."""

    type = "files.file.trashed"


class FileRestored(_AboutTheFileItself):
    """Back from the trash, with what was trashed along with it."""

    type = "files.file.restored"

    # False for a folder that came back alone, because something it holds was
    # restored (``recursive``, handed to ``emit()``): the rest of what was
    # trashed with it stays in the trash.
    is_recursive = serializers.SerializerMethodField()

    def get_is_recursive(self, file) -> bool:
        return self.context.get("recursive", True)


class FileDeleted(_AboutTheFileItself):
    """Gone for good. A folder speaks for all it held, as for the trash.

    Always handed its recipients (``to``): the rows that say who reached the
    file are gone with it by the time the event goes out.
    """

    type = "files.file.deleted"


class LockAcquired(_AboutPartOfAFile):
    """The file has a holder it did not have: nobody else writes it until
    ``files.lock.released``, or until someone else is announced as its holder
    (a lock past its deadline, taken before it was cleared)."""

    type = "files.lock.acquired"

    # The one who took it, under the name the lock itself gives them.
    actor = None
    locked_by = ActorField()


class LockReleased(_AboutPartOfAFile):
    """Nobody holds the file anymore: handed back, or past its deadline."""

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
