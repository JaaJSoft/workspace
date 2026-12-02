from workspace.core.sse_registry import MailboxSSEProvider

SLUG = "projects"


class ProjectsSSEProvider(MailboxSSEProvider):
    slug = SLUG
