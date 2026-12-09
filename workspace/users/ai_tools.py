"""AI chat tools for user presence."""

import json

from pydantic import BaseModel, Field
from pydantic_ai import RunContext

from workspace.ai.tool_registry import ToolDeps, ToolError, ToolProvider, tool


class CheckUserStatusParams(BaseModel):
    username: str = Field(description="The username of the person to check.")


class SearchUsersParams(BaseModel):
    query: str = Field(
        description="Part of a name or username to look for (min 2 characters)."
    )


class ListOnlineUsersParams(BaseModel):
    limit: int = Field(
        default=20, description="Maximum number of users to return (default 20)."
    )


class UsersToolProvider(ToolProvider):
    @tool(
        badge_icon="👤",
        badge_label="Checked status",
        badge_running_label="Checking status",
        detail_key="username",
        concurrent=True,
    )
    def check_user_status(
        self, ctx: RunContext[ToolDeps], args: CheckUserStatusParams
    ) -> str:
        """Check whether a specific colleague is online, away, busy, or offline. \
Also returns their last-seen time if offline. \
Call this when the user asks if someone is available, reachable, or what their status is."""
        user = ctx.deps.user
        username = args.username.strip()
        if not username:
            raise ToolError("username is required")
        from django.contrib.auth import get_user_model

        from workspace.users.services.presence import get_last_seen, get_status

        User = get_user_model()
        try:
            target = User.objects.get(username__iexact=username, is_active=True)
        except User.DoesNotExist:
            raise ToolError(f'User "{username}" not found.') from None
        status = get_status(target.id)
        display_name = target.get_full_name() or target.username
        last_seen = get_last_seen(target.id)
        info = {
            "username": target.username,
            "display_name": display_name,
            "status": status,
        }
        if status == "offline" and last_seen:
            from workspace.users.services.settings import get_user_timezone

            local_seen = last_seen.astimezone(get_user_timezone(user))
            info["last_seen"] = local_seen.strftime("%Y-%m-%d %H:%M")
        return json.dumps(info)

    @tool(
        badge_icon="🔎",
        badge_label="Searched people",
        badge_running_label="Searching people",
        detail_key="query",
        concurrent=True,
    )
    def search_users(self, ctx: RunContext[ToolDeps], args: SearchUsersParams) -> str:
        """Find colleagues by a partial name or username, returning their exact username \
and display name (up to 10 matches, excluding yourself and other assistants). \
Call this first whenever the user names a person informally ("is Marie around?", "share it with Tom") \
and you need the exact username for another tool — check_user_status, event attendees, \
task assignment, file sharing."""
        user = ctx.deps.user
        from workspace.users.queries import MIN_SEARCH_QUERY_LENGTH, search_people

        query = args.query.strip()
        if len(query) < MIN_SEARCH_QUERY_LENGTH:
            raise ToolError(
                f"query must be at least {MIN_SEARCH_QUERY_LENGTH} characters"
            )

        matches = search_people(query, requesting_user=user)
        if not matches:
            return f'No colleague found matching "{query}".'
        return json.dumps(
            [
                {
                    "username": u.username,
                    "display_name": u.get_full_name() or u.username,
                }
                for u in matches
            ],
            ensure_ascii=False,
        )

    @tool(
        badge_icon="👥",
        badge_label="Listed online users",
        badge_running_label="Listing online users",
        concurrent=True,
    )
    def list_online_users(
        self, ctx: RunContext[ToolDeps], args: ListOnlineUsersParams
    ) -> str:
        """List all users who are currently online, away, or busy (excludes offline users and bots). \
Call this when the user asks who is available, who is online, or wants an overview of active colleagues."""
        limit = min(args.limit, 50)
        from django.contrib.auth import get_user_model

        from workspace.users.services.presence import get_online_user_ids, get_statuses

        User = get_user_model()
        online_ids = get_online_user_ids()
        if not online_ids:
            return "No users are currently online."
        statuses = get_statuses(online_ids)
        users = User.objects.filter(id__in=online_ids, is_active=True).exclude(
            bot_profile__isnull=False,
        )[:limit]
        results = []
        for u in users:
            display_name = u.get_full_name() or u.username
            status = statuses.get(u.id, "offline")
            results.append(f"{display_name} (@{u.username}) — {status}")
        if not results:
            return "No users are currently online."
        return "\n".join(results)
