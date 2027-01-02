"""AI tools for the Files module.

A bot browses, reads and reorganises the user's files through these. Every
node is named by its UUID, never by a path: a path is only unique inside one
tree, and a share reaches a file whose folders the reader cannot open.

Nothing here decides who may do what. Reads go through the access helpers of
``files.queries``, writes through the services WebDAV and the batch
operations call, so the action registry, the locks, the quota and the
quarantine apply as they do everywhere else. A node the user cannot reach is
answered exactly like one that does not exist.
"""

import json
import logging
import uuid as uuid_mod
from datetime import date
from typing import Literal

from celery.exceptions import SoftTimeLimitExceeded
from django.core.files.base import ContentFile
from django.db.models import F
from django.utils.translation import gettext_lazy
from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.messages import ToolReturn

from workspace.ai.services.vision import image_part
from workspace.ai.tool_registry import (
    ToolDeps,
    ToolError,
    ToolProvider,
    asked_first,
    tool,
)
from workspace.files.models import File

logger = logging.getLogger(__name__)

# How many entries a listing or a search hands the model at once.
LIST_LIMIT = 100
FIND_LIMIT = 50
# How many nodes one call may move, rename, copy or trash. Each is a full
# pass through the services, inside the reply the user is waiting for.
BATCH_LIMIT = 50
# A model looping on its own output would otherwise write megabytes.
CONTENT_MAX_CHARS = 100_000
# How much of a file's text a read hands the model.
READ_MAX_CHARS = 32_768
# The version of a file that holds no byte yet, which has no hash to go by.
EMPTY_VERSION = "empty"
# Days the database can still convert to and from every user's zone.
EARLIEST_DAY = date(1970, 1, 1)
LATEST_DAY = date(9000, 1, 1)

# Names the write a confirmation token may redeem, so one minted here can
# never be spent on another tool's pending action.
UPDATE_ACTION = "files.update"

FILE_NOT_FOUND = "File not found."
FOLDER_NOT_FOUND = "Folder not found."
DESTINATION_NOT_FOUND = "Folder not found, or you cannot add to it."


class ReadFileParams(BaseModel):
    # Typed as ``uuid.UUID`` so Pydantic rejects malformed values at the
    # tool-call boundary, before reaching ``filter(uuid=...)`` which would
    # otherwise raise ValidationError -> 500.
    uuid: uuid_mod.UUID = Field(description="The UUID of the file to read.")


class ListFolderParams(BaseModel):
    folder: uuid_mod.UUID | None = Field(
        default=None,
        description=(
            "UUID of the folder to list. Leave empty for the top level: the "
            "user's own files, their group folders and the files shared with "
            "them."
        ),
    )


class FindFilesParams(BaseModel):
    name: str = Field(
        default="",
        description=(
            "Part of the name to look for, ignoring case and accents. Leave "
            "empty to match any name."
        ),
    )
    kind: Literal["any", "file", "folder"] = Field(
        default="any", description="Only files, only folders, or both."
    )
    folder: uuid_mod.UUID | None = Field(
        default=None,
        description="Only look inside this folder, at any depth.",
    )
    min_size: int | None = Field(
        default=None, ge=0, description="Smallest size in bytes. Files only."
    )
    max_size: int | None = Field(
        default=None, ge=0, description="Largest size in bytes. Files only."
    )
    modified_after: date | None = Field(
        default=None,
        ge=EARLIEST_DAY,
        le=LATEST_DAY,
        description="Only what changed on or after this day (YYYY-MM-DD).",
    )
    modified_before: date | None = Field(
        default=None,
        ge=EARLIEST_DAY,
        le=LATEST_DAY,
        description="Only what changed on or before this day (YYYY-MM-DD).",
    )
    sort: Literal["newest", "oldest", "largest", "smallest", "name"] = Field(
        default="newest", description="Which matches come first."
    )
    limit: int = Field(
        default=20, ge=1, le=FIND_LIMIT, description="How many matches to return."
    )


class CreateFileParams(BaseModel):
    name: str = Field(
        max_length=255,
        description="Name of the file with its extension, e.g. notes.md.",
    )
    content: str = Field(
        default="",
        max_length=CONTENT_MAX_CHARS,
        description="The full text of the file. Empty creates an empty file.",
    )
    folder: uuid_mod.UUID | None = Field(
        default=None,
        description=(
            "UUID of the folder to create it in. Leave empty for the top "
            "level of the user's own files."
        ),
    )


class UpdateFileParams(BaseModel):
    file: uuid_mod.UUID | None = Field(
        default=None, description="UUID of the text file to rewrite."
    )
    content: str = Field(
        default="",
        max_length=CONTENT_MAX_CHARS,
        description="The full new text. It replaces everything the file holds.",
    )
    version: str = Field(
        default="",
        description=(
            "The version read_file gave for this file. Proof that the new "
            "text was written from what the file holds now."
        ),
    )
    confirmation_token: str = Field(
        default="",
        description=(
            "The token a first call returned, once the user has agreed. "
            "Leave empty on the first call."
        ),
    )


class CreateFolderParams(BaseModel):
    name: str = Field(max_length=255, description="Name of the new folder.")
    folder: uuid_mod.UUID | None = Field(
        default=None,
        description=(
            "UUID of the folder to create it in. Leave empty for the top "
            "level of the user's own files."
        ),
    )


class MoveFilesParams(BaseModel):
    files: list[uuid_mod.UUID] = Field(
        min_length=1,
        max_length=BATCH_LIMIT,
        description="UUIDs of the files and folders to move.",
    )
    destination: uuid_mod.UUID | None = Field(
        default=None,
        description=(
            "UUID of the folder to move them into. Leave empty for the top "
            "level of the user's own files."
        ),
    )


class Rename(BaseModel):
    file: uuid_mod.UUID = Field(description="UUID of the file or folder.")
    name: str = Field(max_length=255, description="Its new name.")


class RenameFilesParams(BaseModel):
    renames: list[Rename] = Field(
        min_length=1,
        max_length=BATCH_LIMIT,
        description="One entry per file or folder to rename.",
    )


class CopyFilesParams(BaseModel):
    files: list[uuid_mod.UUID] = Field(
        min_length=1,
        max_length=BATCH_LIMIT,
        description="UUIDs of the files and folders to copy.",
    )
    destination: uuid_mod.UUID | None = Field(
        default=None,
        description=(
            "UUID of the folder to copy them into. Leave empty for the top "
            "level of the user's own files."
        ),
    )


class TrashFilesParams(BaseModel):
    files: list[uuid_mod.UUID] = Field(
        min_length=1,
        max_length=BATCH_LIMIT,
        description="UUIDs of the files and folders to move to the trash.",
    )


def _reachable(user, node_uuid):
    """The live node *node_uuid* names, with *user*'s permission on it.

    ``(None, None)`` for a node that does not exist, is in the trash or is
    out of reach: the caller cannot tell the three apart, and must not.
    """
    from workspace.files.queries import get_permission

    node = File.objects.filter(pk=node_uuid, deleted_at__isnull=True).first()
    if node is None:
        return None, None
    permission = get_permission(user, node)
    if permission is None:
        return None, None
    return node, permission


def _destination(user, folder_uuid):
    """The folder a write lands in, None standing for the user's own root.

    A folder the user cannot add to is refused in the words of one that does
    not exist, whether or not they can see it.
    """
    from workspace.files.queries import can_create_in

    if folder_uuid is None:
        return None
    folder = File.objects.filter(pk=folder_uuid).first()
    if folder is None or not can_create_in(user, folder):
        raise ToolError(DESTINATION_NOT_FOUND)
    return folder


def _valid_name(value):
    """*value* as a node name, composed, or the reason it cannot be one."""
    from rest_framework import serializers

    from workspace.files.serializers import validate_node_name

    name = value.strip()
    if not name:
        raise ToolError("A name is required.")
    try:
        return validate_node_name(name)
    except serializers.ValidationError as error:
        raise ToolError(str(error.detail[0])) from None


def _refusal_text(reason):
    """How a refusal of the file services reads, in the user's language."""
    from workspace.files.serializers import OPERATION_ERROR_MESSAGES

    return str(OPERATION_ERROR_MESSAGES.get(reason, OPERATION_ERROR_MESSAGES["failed"]))


def _holds_text(label, category):
    """Whether a file typed *label* is one a text write can produce.

    A type the detection does not know is given the benefit of the doubt:
    a ``Makefile`` or a ``README`` has no extension to go by.
    """
    from workspace.files.services import detection

    return category == "unknown" or bool(detection.get_label_info(label).get("is_text"))


def _version(node):
    """What names the content *node* holds now, for a rewrite to quote."""
    return node.content_hash or EMPTY_VERSION


def _shown_whole(node, text):
    """Whether *text*, what a read shows of *node*, is its content to the
    letter, the white space around it aside.

    A rewrite starts from what was read, so anything the read left out is
    lost with it: the end of a long file, the markup of an HTML page, the
    bytes of a file that is not UTF-8 text at all.
    """
    if not _holds_text(node.type, node.category):
        return False
    if text is None:
        return not node.size
    # No character takes more than four bytes, so a file a read shows whole
    # is no longer than this. A longer one is not compared by its beginning:
    # what follows a long run of white space would pass for the end.
    longest = READ_MAX_CHARS * 4
    try:
        with node.content.open("rb") as handle:
            stored = handle.read(longest + 1)
        return len(stored) <= longest and stored.decode().strip() == text
    except OSError, ValueError:
        return False


def _entry(node, user_tz):
    entry = {
        "uuid": str(node.uuid),
        "name": node.name,
        "node_type": node.node_type,
        "updated_at": node.updated_at.astimezone(user_tz).strftime("%Y-%m-%d %H:%M"),
    }
    if node.node_type == File.NodeType.FILE:
        entry["type"] = node.type or ""
        entry["size"] = node.size or 0
    return entry


def _without_shortcuts(nodes):
    """*nodes* less the shortcuts: what one opens is found under its own
    name, and a shortcut holds nothing to read."""
    return nodes.exclude(node_type=File.NodeType.SHORTCUT)


def _listing(nodes, user_tz):
    """The first entries of *nodes* and how many there are in all."""
    shown = [_entry(node, user_tz) for node in nodes[:LIST_LIMIT]]
    total = len(shown) if len(shown) < LIST_LIMIT else nodes.count()
    return shown, total


def _each(user, uuids, act):
    """Run *act* on each node of *uuids* and report what became of it.

    A node is read again right before its turn, as the batch operations do:
    an earlier item of the same call may have moved the folder it sits in.
    One that does not exist and one out of reach get the same answer.
    """
    from workspace.files.queries import get_permission
    from workspace.files.services.refusals import Refused

    items = []
    done = 0
    for node_uuid in dict.fromkeys(uuids):
        item = {"uuid": str(node_uuid)}
        items.append(item)
        node = File.objects.filter(pk=node_uuid, deleted_at__isnull=True).first()
        if node is None or get_permission(user, node) is None:
            item["error"] = _refusal_text("not_found")
            continue
        item["name"] = node.name
        try:
            item.update(act(node))
        except Refused as refused:
            item["error"] = _refusal_text(refused.reason)
        except ToolError as error:
            item["error"] = error.reason
        except SoftTimeLimitExceeded:
            # The reply is out of time: this is the run's to hear about.
            raise
        except Exception:
            # One item failing must not hide what the others became.
            logger.exception("File tool failed on an item")
            item["error"] = _refusal_text("failed")
        else:
            done += 1
    return json.dumps(
        {"done": done, "failed": len(items) - done, "items": items},
        ensure_ascii=False,
    )


class FilesToolProvider(ToolProvider):
    instructions = (
        "## Files\n"
        "You can browse, read and reorganise the user's files. Ground rules:\n"
        "- Files and folders are named by UUID, never by path. Get one from "
        "list_folder, find_files or search_everything before acting on it.\n"
        "- list_folder with no folder shows the top level; call it again "
        "with a folder's UUID to go down.\n"
        "- trash_files is safe: the user can restore from the trash.\n"
        "- update_file replaces a whole file and its previous text is lost: "
        "read the file first, pass the version read_file gives, and the user "
        "is always asked before anything is written.\n"
        "- You only write text files. Never try to produce a PDF, an office "
        "document or an image with create_file."
    )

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
Call this after finding a file via list_folder, find_files or search_everything to get its content, \
or when the user asks to read, open, view, or see a specific file. \
A scan with no text layer has nothing to return, and says so. \
A long text is cut and says so. A text file shown whole comes with its version, which update_file asks for."""
        user = ctx.deps.user
        from workspace.files.queries import can_access
        from workspace.files.services.content_reading import (
            ImageTooLarge,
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
        try:
            raw, mime = read_image_content(file_obj)
        except ImageTooLarge:
            raise ToolError(
                f'"{file_obj.name}" is too large an image to show.'
            ) from None
        # An image no model can be shown (one that cannot be decoded) goes on to
        # the text readers, rather than failing the whole request to the backend.
        image = image_part(raw, mime) if raw is not None else None
        if image is not None:
            return ToolReturn(return_value="Here is the image:", content=[image])

        # Fall back to text
        text = read_text_content(file_obj, max_bytes=READ_MAX_CHARS)
        whole = _shown_whole(file_obj, text)
        if text is None and not whole:
            raise ToolError(f'Cannot read "{file_obj.name}": unsupported file type.')
        header = f"File: {file_obj.name}"
        if file_obj.type:
            header += f" ({file_obj.type})"
        if whole:
            header += f"\nVersion: {_version(file_obj)}"
        elif len(text) >= READ_MAX_CHARS:
            header += (
                f"\nTruncated: only the first {READ_MAX_CHARS} characters are shown."
            )
        return f"{header}\n\n{text or ''}"

    @tool(
        badge_icon="📂",
        badge_label="Listed folder",
        badge_running_label="Listing folder",
        concurrent=True,
    )
    def list_folder(self, ctx: RunContext[ToolDeps], args: ListFolderParams) -> str:
        """List what a folder holds: the name, UUID, type, size and last change of each file and folder in it, folders first. \
Call it with no folder to see the top level - the user's own files, the folders of their groups and the files shared with them - \
then with a folder's UUID to go down into it. \
Use this to browse or to see what is in a place; use find_files to look for something by name, size or date wherever it is."""
        user = ctx.deps.user
        from workspace.files.queries import (
            get_permission,
            shared_files_qs,
            user_group_files_qs,
            visible_path,
        )
        from workspace.files.services import listing
        from workspace.users.services.settings import get_user_timezone

        user_tz = get_user_timezone(user)
        if args.folder is None:
            own, own_total = _listing(
                _without_shortcuts(
                    listing.view_nodes(user, listing.ListingView())
                ).folders_first(),
                user_tz,
            )
            groups, _ = _listing(
                user_group_files_qs(user)
                .filter(parent__isnull=True, node_type=File.NodeType.FOLDER)
                .name_ordered(),
                user_tz,
            )
            shared, shared_total = _listing(
                shared_files_qs(user).name_ordered(), user_tz
            )
            return json.dumps(
                {
                    "folder": None,
                    "total": own_total,
                    "items": own,
                    "group_folders": groups,
                    "shared_with_me_total": shared_total,
                    "shared_with_me": shared,
                },
                ensure_ascii=False,
            )

        folder = listing.listable_folder(user, args.folder)
        if folder is None:
            raise ToolError(FOLDER_NOT_FOUND)
        children = _without_shortcuts(
            listing.view_nodes(user, listing.ListingView(folder=folder))
        )
        items, total = _listing(children.folders_first(), user_tz)
        return json.dumps(
            {
                "folder": folder.name,
                "path": visible_path(folder, get_permission(user, folder)),
                "total": total,
                "items": items,
            },
            ensure_ascii=False,
        )

    @tool(
        badge_icon="🔍",
        badge_label="Searched files",
        badge_running_label="Searching files",
        detail_key="name",
        concurrent=True,
    )
    def find_files(self, ctx: RunContext[ToolDeps], args: FindFilesParams) -> str:
        """Find files and folders among everything the user can access (theirs, their groups', and what is shared with them) by name, size, date or place. \
Every filter is optional and they combine: part of the name, files or folders only, inside one folder at any depth, a size range in bytes, a range of days it last changed in. \
It looks at names and properties, never inside the files: when the user describes what is written in a file ("the note about the catamaran"), call search_everything instead. \
Returns the matches with their UUID, and how many there are in all. \
Call it for "my budget spreadsheet", "the largest files", "what changed last week", "every PDF in Reports"."""
        user = ctx.deps.user
        from workspace.common.datetimes import local_date_range
        from workspace.files.queries import accessible_file_ids
        from workspace.files.search import in_browsable_tree, reachable_parent_ids
        from workspace.users.services.settings import get_user_timezone

        user_tz = get_user_timezone(user)
        matches = _without_shortcuts(
            File.objects.filter(pk__in=accessible_file_ids(user, include_deleted=False))
        )
        name = args.name.strip()
        if name:
            matches = matches.filter(name__ficontains=name)
        if args.kind != "any":
            matches = matches.filter(node_type=args.kind)
        if args.folder is not None:
            folder, _ = _reachable(user, args.folder)
            if folder is None or folder.node_type != File.NodeType.FOLDER:
                raise ToolError(FOLDER_NOT_FOUND)
            matches = matches.filter(folder._descendant_filter(include_self=False))
        if args.min_size is not None:
            matches = matches.filter(size__gte=args.min_size)
        if args.max_size is not None:
            matches = matches.filter(size__lte=args.max_size)
        if args.min_size is not None or args.max_size is not None:
            matches = matches.filter(node_type=File.NodeType.FILE)
        # A day is the user's: the last hour of theirs is already tomorrow,
        # or still yesterday, where the server keeps its clock.
        if args.modified_after is not None:
            start, _ = local_date_range(
                args.modified_after, args.modified_after, user_tz
            )
            matches = matches.filter(updated_at__gte=start)
        if args.modified_before is not None:
            _, end = local_date_range(
                args.modified_before, args.modified_before, user_tz
            )
            matches = matches.filter(updated_at__lt=end)

        if args.sort in ("largest", "smallest"):
            # A folder has no size to be ranked by, and an empty file may
            # hold none: it is the smallest there is on either database.
            matches = matches.filter(node_type=File.NodeType.FILE)
        ordering = {
            "newest": "-updated_at",
            "oldest": "updated_at",
            "largest": F("size").desc(nulls_last=True),
            "smallest": F("size").asc(nulls_first=True),
        }.get(args.sort)
        if ordering is None:
            matches = matches.name_ordered()
        else:
            matches = matches.order_by(ordering, "pk")

        found = list(matches.select_related("parent")[: args.limit])
        if not found:
            return "No file matches."
        total = len(found) if len(found) < args.limit else matches.count()

        reachable_parents = reachable_parent_ids(user, found)
        items = []
        for node in found:
            entry = _entry(node, user_tz)
            # A folder the user cannot open is not theirs to name.
            browsable = in_browsable_tree(node, user, reachable_parents)
            if node.parent is not None and browsable:
                entry["parent_folder"] = node.parent.name
                entry["parent_uuid"] = str(node.parent_id)
            else:
                entry["parent_folder"] = ""
            entry["shared_with_me"] = not browsable
            items.append(entry)
        return json.dumps({"total": total, "items": items}, ensure_ascii=False)

    @tool(
        badge_icon="📝",
        badge_label="Created a file",
        badge_running_label="Creating a file",
        detail_key="name",
    )
    def create_file(self, ctx: RunContext[ToolDeps], args: CreateFileParams) -> str:
        """Create a new text file: Markdown, plain text, CSV, JSON, HTML, code. \
Give its name with the extension and its full text; it goes at the top level of the user's own files unless a folder is given. \
A name already taken in that folder is refused - pick another one, or call update_file to rewrite the existing file. \
Only text: this cannot produce a PDF, an office document or an image."""
        user = ctx.deps.user
        from workspace.files.services import detection, tree
        from workspace.files.services.refusals import Refused, refusals

        name = _valid_name(args.name)
        named = detection.detect_from_name(name, text=True)
        if not _holds_text(named.label, named.group or "unknown"):
            raise ToolError(
                f'"{name}" is not a text file. Only text files can be written: '
                "Markdown, plain text, CSV, JSON, HTML, code."
            )
        parent = _destination(user, args.folder)
        try:
            with refusals():
                created = tree.create_file(
                    user,
                    name,
                    parent=parent,
                    content=ContentFile(args.content.encode(), name=name),
                    acting_user=user,
                )
        except Refused as refused:
            raise ToolError(_refusal_text(refused.reason)) from None
        return json.dumps(
            {
                "uuid": str(created.uuid),
                "name": created.name,
                "folder": parent.name if parent is not None else None,
                "size": created.size or 0,
            },
            ensure_ascii=False,
        )

    @tool(
        badge_icon="✏️",
        badge_label="Rewrote a file",
        badge_running_label="Rewriting a file",
        badge_asked_label=gettext_lazy("Asked to rewrite a file"),
    )
    def update_file(
        self, ctx: RunContext[ToolDeps], args: UpdateFileParams
    ) -> str | ToolReturn:
        """Replace the whole text of an existing text file. \
Read the file first with read_file: it gives the version to pass here, and the new text is that text with your changes - whatever you leave out is gone. \
The previous text is lost for good, so this takes two calls: the first, with the file, its version and its new text, writes nothing and asks the user to confirm; \
the second, with only the confirmation_token the first one returned, writes exactly what the user was asked about. \
Only a file read_file shows whole can be rewritten: plain text, Markdown, CSV, JSON, code. \
One it cuts short, or shows without its markup (HTML, XML), has no version; to add a new file, call create_file."""
        user = ctx.deps.user
        conversation_id = ctx.deps.conversation_id
        from workspace.ai.services.confirmation import request_bound_confirmation
        from workspace.files.queries import FilePermission
        from workspace.files.services.content_reading import read_text_content
        from workspace.files.services.refusals import Refused, require_unlocked

        token = args.confirmation_token.strip()
        if token:
            return self._update_confirmed(user, conversation_id, token)
        if args.file is None:
            raise ToolError("Give the UUID of the file to rewrite.")

        node, permission = _reachable(user, args.file)
        if node is None:
            raise ToolError(FILE_NOT_FOUND)
        if node.node_type != File.NodeType.FILE:
            raise ToolError(f'"{node.name}" is not a file.')
        if permission < FilePermission.WRITE:
            raise ToolError(_refusal_text("not_replaceable"))
        try:
            require_unlocked(user, node)
        except Refused as refused:
            raise ToolError(_refusal_text(refused.reason)) from None
        shown = read_text_content(node, max_bytes=READ_MAX_CHARS)
        if not _shown_whole(node, shown):
            raise ToolError(
                f'"{node.name}" cannot be rewritten: read_file does not show it '
                "whole. It is too long, is not plain text, or is in a format "
                "whose markup a read leaves out."
            )
        if args.version.strip() != _version(node):
            raise ToolError(
                "That is not the version the file is in now: it changed since "
                "you read it, or you have not read it. Call read_file again "
                "and write the new text from what it shows."
            )

        size = len(args.content.encode())
        token = request_bound_confirmation(
            ctx.deps.context,
            (
                f'Replace the content of "{node.name}"? '
                "Its current content will be lost."
            ),
            action=UPDATE_ACTION,
            user=user,
            conversation_id=conversation_id,
            payload={
                "file": str(node.uuid),
                "content": args.content,
                # The version the user was asked about: one that changed
                # since is not the one they agreed to lose.
                "expected_hash": node.content_hash,
            },
            options=["Yes, replace it", "No, cancel"],
        )
        return asked_first(
            json.dumps(
                {
                    "status": "awaiting confirmation",
                    "confirmation_token": token,
                    "file": node.name,
                    "current_size": node.size or 0,
                    "new_size": size,
                    "note": (
                        "Nothing has been written. The user has been asked; call "
                        "update_file again with confirmation_token only if they "
                        "agree."
                    ),
                },
                ensure_ascii=False,
            )
        )

    def _update_confirmed(self, user, conversation_id, token):
        """Write the text a confirmation round pinned to *token*.

        The file and the text come from the pin, never from the model's
        arguments, and the access is judged again: the answer may come ten
        minutes after the question.
        """
        from workspace.ai.services.confirmation import consume_bound_confirmation
        from workspace.files.queries import FilePermission
        from workspace.files.services.content_writes import update_content
        from workspace.files.services.refusals import Refused, refusals

        pending = consume_bound_confirmation(
            UPDATE_ACTION, user, conversation_id, token
        )
        if pending is None:
            raise ToolError(
                "That confirmation cannot be used: the user did not pick the "
                "option that approves it, or it expired or was already used. "
                "Nothing was written. If they want it written, call update_file "
                "again without a token to ask them afresh."
            )
        node, permission = _reachable(user, pending["file"])
        if node is None or node.node_type != File.NodeType.FILE:
            raise ToolError(FILE_NOT_FOUND)
        if permission < FilePermission.WRITE:
            raise ToolError(_refusal_text("not_replaceable"))
        try:
            with refusals():
                update_content(
                    node,
                    ContentFile(pending["content"].encode(), name=node.name),
                    name=node.name,
                    acting_user=user,
                    expected_hash=pending["expected_hash"],
                )
        except Refused as refused:
            raise ToolError(
                f"{_refusal_text(refused.reason)} Nothing was written."
            ) from None
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            # The service raises only before its write commits.
            logger.exception("File tool failed while rewriting a file")
            raise ToolError(
                "Something went wrong while writing. Nothing was written."
            ) from None
        return json.dumps(
            {"uuid": str(node.uuid), "name": node.name, "size": node.size or 0},
            ensure_ascii=False,
        )

    @tool(
        badge_icon="📁",
        badge_label="Created a folder",
        badge_running_label="Creating a folder",
        detail_key="name",
    )
    def create_folder(self, ctx: RunContext[ToolDeps], args: CreateFolderParams) -> str:
        """Create an empty folder, at the top level of the user's own files unless a parent folder is given. \
Returns its UUID, to create or move things into it. A name already taken there is refused."""
        user = ctx.deps.user
        from workspace.files.services import tree
        from workspace.files.services.refusals import Refused, refusals

        name = _valid_name(args.name)
        parent = _destination(user, args.folder)
        try:
            with refusals():
                created = tree.create_folder(
                    user, name, parent=parent, acting_user=user
                )
        except Refused as refused:
            raise ToolError(_refusal_text(refused.reason)) from None
        return json.dumps(
            {
                "uuid": str(created.uuid),
                "name": created.name,
                "folder": parent.name if parent is not None else None,
            },
            ensure_ascii=False,
        )

    @tool(
        badge_icon="📦",
        badge_label="Moved files",
        badge_running_label="Moving files",
    )
    def move_files(self, ctx: RunContext[ToolDeps], args: MoveFilesParams) -> str:
        """Move files and folders into another folder, or to the top level of the user's own files when no destination is given. \
A folder moves with everything it holds. Takes several at once and reports each one: moved, or why not. \
One whose name is already taken in the destination is left where it was - rename it first with rename_files. \
To change a name without moving, call rename_files."""
        user = ctx.deps.user
        from workspace.files.services.transfers import OnConflict, Outcome, move_item

        def move(node):
            # Read again for every item, as the node is: the previous one
            # may have moved the destination itself.
            result = move_item(
                user, node, _destination(user, args.destination), OnConflict.ERROR
            )
            if result.outcome == Outcome.SKIPPED:
                return {"result": "already there"}
            return {"result": "moved"}

        _destination(user, args.destination)
        return _each(user, args.files, move)

    @tool(
        badge_icon="✏️",
        badge_label="Renamed files",
        badge_running_label="Renaming files",
    )
    def rename_files(self, ctx: RunContext[ToolDeps], args: RenameFilesParams) -> str:
        """Rename files and folders, each staying in its folder. \
Takes several at once, one new name per item, and reports each one: renamed, or why not. \
Keep a file's extension unless the user asks to change it. A name already taken in the same folder is refused."""
        user = ctx.deps.user
        from workspace.files.services.transfers import Outcome, move_item

        wanted = {rename.file: rename.name for rename in args.renames}

        def rename(node):
            name = _valid_name(wanted[node.pk])
            result = move_item(user, node, node.parent, name=name)
            if result.outcome == Outcome.SKIPPED:
                return {"result": "already named so"}
            return {"result": "renamed", "name": node.name}

        return _each(user, wanted, rename)

    @tool(
        badge_icon="📑",
        badge_label="Copied files",
        badge_running_label="Copying files",
    )
    def copy_files(self, ctx: RunContext[ToolDeps], args: CopyFilesParams) -> str:
        """Copy files and folders into a folder, or to the top level of the user's own files when no destination is given. \
A folder is copied with what it holds, less any file held in quarantine. Takes several at once and reports each one with the UUID and the name of its copy. \
When the name is taken in the destination the copy gets a free one, which the report gives."""
        user = ctx.deps.user
        from workspace.files.services.transfers import OnConflict, copy_item

        def copy(node):
            result = copy_item(
                user, node, _destination(user, args.destination), OnConflict.RENAME
            )
            report = {
                "result": "copied",
                "copy_uuid": str(result.node.uuid),
                "copy_name": result.node.name,
            }
            if result.left_out:
                report["result"] = "copied without its files in quarantine"
                report["left_out"] = [node.name for node in result.left_out]
            return report

        _destination(user, args.destination)
        return _each(user, args.files, copy)

    @tool(
        badge_icon="🗑️",
        badge_label="Trashed files",
        badge_running_label="Trashing files",
    )
    def trash_files(self, ctx: RunContext[ToolDeps], args: TrashFilesParams) -> str:
        """Move files and folders to the trash. A folder goes with everything it holds. \
They stay recoverable: the user can restore them from the trash of their files. \
Takes several at once and reports each one: trashed, or why not."""
        user = ctx.deps.user
        from workspace.files.services.trash import trash_item

        def trash(node):
            trash_item(user, node)
            return {"result": "moved to the trash"}

        return _each(user, args.files, trash)
