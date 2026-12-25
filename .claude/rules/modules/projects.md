---
paths:
  - "workspace/projects/**"
---

# Projects

## Projects - `workspace.projects.queries`

```python
from workspace.projects.queries import get_project_role, project_users, user_project_ids

# Projects the user can access (active membership OR attached auth.Group):
project_ids = user_project_ids(user)

# Admin-only narrowing (group access never grants admin):
admin_ids = user_project_ids(user, role='admin')

# Single-project role check - returns 'admin', 'member', or None:
role = get_project_role(user, project)

# Reverse direction - all users who can access a project (members + group members):
users = project_users(project)
```

Task-level queries filter with `project_id__in=user_project_ids(user)` - see `assigned_open_tasks` in the same module for the canonical pattern (it also excludes archived projects and done statuses).
