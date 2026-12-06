"""The events the projects module announces.

One type per thing a project holds and per thing that happens to it. Each
names what it is about and never its content: a page re-renders through its
own access-checked views, another reader asks the API.

``revision`` numbers the changes of a project: a page ignores an event at or
below the revision it was rendered at, which is how the page that made a
change skips its own echo.
"""

from rest_framework import serializers

from workspace.core.events import Event

from .queries import project_users
from .services.revisions import next_revision


class _InAProject(Event):
    """Told to everyone who can open the project, the author included: their
    other pages must follow too.

    Announced by the service that makes the change, and by it alone,
    through ``services.announcements.announce``, which hands the class what
    the event is about and the project it is told to.
    """

    project = serializers.UUIDField()
    revision = serializers.SerializerMethodField()

    def get_revision(self, about) -> int:
        return next_revision(about["project"])

    @staticmethod
    def recipients(about, context):
        return [user.pk for user in project_users(context["project"])]


class _AboutAProject(_InAProject):
    """About the project itself, which is the event's ``uuid``."""

    project = None
    uuid = serializers.UUIDField(source="project")


class ProjectCreated(_AboutAProject):
    type = "projects.project.created"


class ProjectUpdated(_AboutAProject):
    """Renamed, described, archived or brought back, given other groups, or
    switched between kanban and scrum."""

    type = "projects.project.updated"


class ProjectDeleted(_AboutAProject):
    """Gone with all it held. Told to those who could open it, read before
    the rows that said so went."""

    type = "projects.project.deleted"


class _AboutARow(_InAProject):
    """About one row of the project, which is the event's ``uuid``."""

    uuid = serializers.UUIDField()


class MemberAdded(_AboutARow):
    type = "projects.member.added"


class MemberUpdated(_AboutARow):
    """Their role changed."""

    type = "projects.member.updated"


class MemberRemoved(_AboutARow):
    """Told to the one taken out too, who may no longer open the project."""

    type = "projects.member.removed"


class StatusCreated(_AboutARow):
    type = "projects.status.created"


class StatusUpdated(_AboutARow):
    type = "projects.status.updated"


class StatusDeleted(_AboutARow):
    """The column is gone, and its tasks are in the one that took them."""

    type = "projects.status.deleted"


class StatusReordered(_InAProject):
    """The columns of the project stand in another order."""

    type = "projects.status.reordered"


class LabelCreated(_AboutARow):
    type = "projects.label.created"


class LabelUpdated(_AboutARow):
    type = "projects.label.updated"


class LabelDeleted(_AboutARow):
    type = "projects.label.deleted"


class EpicCreated(_AboutARow):
    type = "projects.epic.created"


class EpicUpdated(_AboutARow):
    type = "projects.epic.updated"


class EpicDeleted(_AboutARow):
    type = "projects.epic.deleted"


class SprintCreated(_AboutARow):
    type = "projects.sprint.created"


class SprintUpdated(_AboutARow):
    type = "projects.sprint.updated"


class SprintDeleted(_AboutARow):
    type = "projects.sprint.deleted"


class SprintStarted(_AboutARow):
    """It runs, and its tasks are on the board."""

    type = "projects.sprint.started"


class SprintCompleted(_AboutARow):
    """It is over, and its unfinished tasks went where the request sent them."""

    type = "projects.sprint.completed"


class TaskCreated(_AboutARow):
    type = "projects.task.created"


class TaskUpdated(_AboutARow):
    """Anything of the task itself: its fields, its column, its sprint, its
    assignees, its labels, who watches it."""

    type = "projects.task.updated"


class TaskDeleted(_AboutARow):
    type = "projects.task.deleted"


class TaskReordered(_InAProject):
    """The tasks of a column stand in another order, the ones dropped into
    it from another column included."""

    type = "projects.task.reordered"

    status = serializers.UUIDField()


class _AboutAPartOfATask(_AboutARow):
    """About a row that belongs to a task, named as ``task``."""

    task = serializers.UUIDField()


class SubtaskCreated(_AboutAPartOfATask):
    type = "projects.subtask.created"


class SubtaskUpdated(_AboutAPartOfATask):
    type = "projects.subtask.updated"


class SubtaskDeleted(_AboutAPartOfATask):
    type = "projects.subtask.deleted"


class SubtaskReordered(_InAProject):
    """The checklist of a task stands in another order."""

    type = "projects.subtask.reordered"

    task = serializers.UUIDField()


class CommentCreated(_AboutAPartOfATask):
    type = "projects.comment.created"


class CommentUpdated(_AboutAPartOfATask):
    type = "projects.comment.updated"


class CommentDeleted(_AboutAPartOfATask):
    type = "projects.comment.deleted"


class AttachmentCreated(_AboutAPartOfATask):
    type = "projects.attachment.created"


class AttachmentDeleted(_AboutAPartOfATask):
    type = "projects.attachment.deleted"


class LinkCreated(_AboutAPartOfATask):
    """A link between two tasks. It names the task it starts from, and is
    told to that task's project. A link between two projects is told to
    those who reach both, once per project, naming that project's task."""

    type = "projects.link.created"


class LinkDeleted(_AboutAPartOfATask):
    type = "projects.link.deleted"


class FileLinkCreated(_AboutAPartOfATask):
    type = "projects.file_link.created"


class FileLinkDeleted(_AboutAPartOfATask):
    type = "projects.file_link.deleted"
