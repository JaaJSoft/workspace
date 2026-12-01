from drf_spectacular.utils import extend_schema

from workspace.common.views import AvailableActionsView

from ..actions import ProjectActionRegistry
from ..models import Project, Task
from ..queries import project_roles


@extend_schema(
    tags=["Projects"],
    summary="Get the actions available on projects and tasks",
    description="The uuids may name projects and tasks alike.",
)
class ProjectAvailableActionsView(AvailableActionsView):
    def get_available_actions(self, uuids):
        user = self.request.user
        projects = list(Project.objects.filter(uuid__in=uuids))
        tasks = list(Task.objects.filter(uuid__in=uuids).select_related("project"))
        rows = [(p, p) for p in projects] + [(t, t.project) for t in tasks]
        # Roles read up front: the registry contract forbids DB queries in actions.
        roles = project_roles(user, [project for _, project in rows])

        available = {}
        for row, project in rows:
            role = roles[project.pk]
            if role is None:
                continue
            available[row.uuid] = ProjectActionRegistry.get_available_actions(
                user, row, role=role, archived=project.is_archived
            )
        return available
