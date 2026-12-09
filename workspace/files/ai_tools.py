"""AI tools for the Files module."""

import json
import uuid as uuid_mod

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.messages import BinaryContent, ToolReturn

from workspace.ai.tool_registry import ToolDeps, ToolError, ToolProvider, tool
from workspace.files.models import File


class ReadFileParams(BaseModel):
    # Typed as ``uuid.UUID`` so Pydantic rejects malformed values at the
    # tool-call boundary, before reaching ``filter(uuid=...)`` which would
    # otherwise raise ValidationError -> 500.
    uuid: uuid_mod.UUID = Field(description="The UUID of the file to read.")


class SearchFilenamesParams(BaseModel):
    query: str = Field(description="The search term to look for in file names.")
    file_type: str = Field(default="", description="Filter by type: file or folder.")


class FilesToolProvider(ToolProvider):
    @tool(
        badge_icon="📄",
        badge_label="Read file",
        badge_running_label="Reading file",
        detail_key="uuid",
        concurrent=True,
    )
    def read_file(
        self, ctx: RunContext[ToolDeps], args: ReadFileParams
    ) -> str | ToolReturn:
        """Read the content of a file by its UUID. Returns text for text files and for documents (PDF, Word, Excel, PowerPoint, OpenDocument, rich text, ebooks), and the image itself for images. \
Call this after finding a file via search_filenames or search_everything to get its content, \
or when the user asks to read, open, view, or see a specific file. \
A scan with no text layer has nothing to return, and says so."""
        user = ctx.deps.user
        from workspace.files.models import File
        from workspace.files.queries import can_access
        from workspace.files.services.content_reading import (
            read_image_content,
            read_text_content,
        )
        from workspace.files.services.scanning.policy import is_blocked

        file_obj = File.objects.filter(uuid=args.uuid).select_related("owner").first()
        if not file_obj or not can_access(user, file_obj):
            raise ToolError("File not found or access denied.")
        if file_obj.node_type != File.NodeType.FILE:
            raise ToolError("This is a folder, not a file.")
        # The content leaves the instance for the configured LLM provider, so
        # the policy applies here exactly as it does to a download.
        if is_blocked(file_obj):
            raise ToolError("File is quarantined.")
        # Try image first
        raw, mime = read_image_content(file_obj)
        if raw is not None:
            return ToolReturn(
                return_value="Here is the image:",
                content=[BinaryContent(data=raw, media_type=mime)],
            )

        # Fall back to text
        text = read_text_content(file_obj, max_bytes=32_768)
        if text is None:
            raise ToolError(f'Cannot read "{file_obj.name}": unsupported file type.')
        header = f"File: {file_obj.name}"
        if file_obj.type:
            header += f" ({file_obj.type})"
        return f"{header}\n\n{text}"

    @tool(
        badge_icon="🔍",
        badge_label="Searched files",
        badge_running_label="Searching files",
        detail_key="query",
        concurrent=True,
    )
    def search_filenames(
        self, ctx: RunContext[ToolDeps], args: SearchFilenamesParams
    ) -> str:
        """Search the files and folders you can access (yours, your groups', and those shared with you) by NAME only - it does not look inside them. \
Returns up to 20 matches with name, type, and parent folder. \
Call this when the user names the file they are after ("open my budget spreadsheet"). \
When they describe what is written inside instead ("the note about the catamaran"), \
call search_everything, which searches file contents too. \
Use read_file with the returned UUID to get the content."""
        user = ctx.deps.user
        query = args.query.strip()
        if not query:
            raise ToolError("query is required")

        from workspace.files.queries import accessible_file_ids
        from workspace.files.search import in_browsable_tree, reachable_parent_ids

        qs = (
            File.objects.filter(
                pk__in=accessible_file_ids(user, include_deleted=False),
                name__ficontains=query,
            )
            .select_related("parent")
            .order_by("-updated_at")
        )

        # The target of a shortcut is found under its own name, and a
        # shortcut has no content to read.
        qs = qs.exclude(node_type=File.NodeType.SHORTCUT)
        file_type = args.file_type.strip().lower()
        if file_type == "file":
            qs = qs.filter(node_type=File.NodeType.FILE)
        elif file_type == "folder":
            qs = qs.filter(node_type=File.NodeType.FOLDER)

        matches = list(qs[:20])
        if not matches:
            return f'No files found matching "{query}".'

        from workspace.users.services.settings import get_user_timezone

        user_tz = get_user_timezone(user)
        reachable_parents = reachable_parent_ids(user, matches)
        results = []
        for f in matches:
            # A folder the user cannot open is not theirs to name.
            browsable = in_browsable_tree(f, user, reachable_parents)
            results.append(
                {
                    "uuid": str(f.uuid),
                    "name": f.name,
                    "node_type": f.node_type,
                    "type": f.type or "",
                    "parent_folder": f.parent.name if f.parent and browsable else "",
                    "shared_with_me": not browsable,
                    "updated_at": f.updated_at.astimezone(user_tz).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                }
            )
        return json.dumps(results, ensure_ascii=False)
