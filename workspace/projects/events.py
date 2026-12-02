"""The events the projects module announces."""

from rest_framework import serializers

from workspace.core.events import Event

from .queries import project_users
from .services.revisions import next_revision


class ProjectChanged(Event):
    """Something of a project changed, a task (``task``, handed to ``emit()``)
    or the project as a whole.

    Told to every member, the author included: their other pages must follow
    too, and the page that made the change skips an event its own refresh
    already covers. The event names what changed and never its content: each
    page re-renders through its own access-checked views.
    """

    type = "projects.project.changed"

    uuid = serializers.UUIDField()
    task = serializers.SerializerMethodField()
    revision = serializers.SerializerMethodField()

    def get_task(self, project) -> str | None:
        task = self.context.get("task")
        return str(task) if task else None

    def get_revision(self, project) -> int:
        return next_revision(project.uuid)

    @staticmethod
    def recipients(project, context):
        return [user.pk for user in project_users(project)]
