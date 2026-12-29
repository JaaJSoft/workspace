import logging
import re

from django.db import DatabaseError
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import NotFound
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.common.exceptions import BadGateway, Conflict
from workspace.common.logging import scrub
from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import unreachable
from workspace.common.stored_content import protect_stored_content
from workspace.common.views import BatchView
from workspace.notifications.services.notifications import mark_sources_read

from ..filters import MessageFilter
from ..models import MailMessage
from ..queries import (
    canonical_folder,
    canonical_folder_id,
    live_messages,
    message_rows,
    user_messages,
)
from ..serializers import (
    MailMessageSerializer,
    MessageBatchDeleteSerializer,
    MessageBatchEditSerializer,
    MessageBatchLabelSerializer,
    MessageBodySerializer,
    MessageDeleteSerializer,
    MessageHeadersSerializer,
)
from ..services import bulk_triage
from ..services.bodies import rendered_body
from ..services.triage import move_to_folder, set_flag, trash_message

logger = logging.getLogger(__name__)

EML_CONTENT_TYPE = "message/rfc822"
_BYTES = {(200, EML_CONTENT_TYPE): bytes}


def _rows(user):
    return message_rows(live_messages(user)).order_by("-date", "-uuid")


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    get=extend_schema(
        summary="List the messages of the caller's accounts",
        description=(
            "The most recent first. A message never carries its body, which "
            "is read at `/body`. Listing a message settles the notification "
            "of its arrival."
        ),
    )
)
class MailMessageListView(CacheControlMixin, ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailMessage.objects.none()
    serializer_class = MailMessageSerializer
    filterset_class = MessageFilter

    def get_queryset(self):
        return _rows(self.request.user)

    def paginate_queryset(self, queryset):
        page = super().paginate_queryset(queryset)
        # Seeing the row in the list is seeing the mail arrive, whatever the
        # filters: the default mail view is a unified inbox.
        mark_sources_read(self.request.user, page)
        return page


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    get=extend_schema(summary="Get a message"),
    patch=extend_schema(
        summary="Flag a message, move it or write its summary",
        description=(
            "`is_read` and `is_starred` are written here whatever the server "
            "answers: the next sync puts back the value of a server that "
            "refused, and only the batch says which messages one refused. "
            "`folder` moves the message, on the server first."
        ),
    ),
    delete=extend_schema(
        summary="Move a message to the Trash, or delete it for good from there",
        description=(
            "Which of the two is decided from the folder the message is in when "
            "the request is served, and an account without a Trash folder "
            "deletes for good. With `trash_only`, nothing is ever deleted for "
            "good: a message already in the Trash stays there, and an account "
            "without a Trash folder answers 409."
        ),
        parameters=[MessageDeleteSerializer],
    ),
)
class MailMessageDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailMessage.objects.none()
    serializer_class = MailMessageSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _rows(self.request.user)

    def perform_update(self, serializer):
        message = serializer.instance
        changes = serializer.validated_data
        target = None
        if "folder" in changes:
            target = canonical_folder(changes["folder"])
            # A folder of another account answers like one that is not there.
            if target.account_id != message.account_id:
                raise unreachable("folder")
        if target is not None and canonical_folder_id(message.folder) != target.pk:
            try:
                move_to_folder(message, target)
            # Ours, not the server's, which may have moved the message already.
            except DatabaseError:
                raise
            except Exception as error:
                logger.warning(
                    "IMAP move failed for message %s: %s", message.uuid, scrub(error)
                )
                raise BadGateway(_("Failed to move the message")) from None
        for field in ("is_read", "is_starred"):
            if field in changes:
                flag = bulk_triage.FLAGS[field, changes[field]]
                if not set_flag(message, flag):
                    logger.warning(
                        "Failed to sync %s to IMAP for %s", field, message.uuid
                    )
        if "ai_summary" in changes:
            message.ai_summary = changes["ai_summary"]
            message.save(update_fields=["ai_summary", "updated_at"])
        # Not the live rows: a move retires the row when the server does not
        # say which UID the copy took, and it is still what the request changed.
        rows = message_rows(user_messages(self.request.user))
        serializer.instance = rows.get(pk=message.pk)

    def perform_destroy(self, message):
        query = MessageDeleteSerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        try:
            outcome = trash_message(
                message, expunge=not query.validated_data["trash_only"]
            )
        # Ours, not the server's, which may have moved the message already.
        except DatabaseError:
            raise
        except Exception as error:
            logger.warning(
                "IMAP move to trash failed for message %s: %s",
                message.uuid,
                scrub(error),
            )
            raise BadGateway(_("Failed to move the message to trash")) from None
        if outcome is None:
            raise Conflict(_("The account has no Trash folder."))


@extend_schema(tags=["Mail - Messages"])
class MailMessageBatchView(BatchView):
    """One change on several messages.

    Each goes through the server of its account, so nothing here can be
    undone: one unknown uuid still refuses the whole request, then the
    answer is the messages that changed. One its server refused, or one that
    had nowhere to go (archived already, of another account than the folder
    or the label), is left out of it. A delete with `trash_only` answers a
    message that was already in the Trash too: it is where it was asked to be.
    """

    permission_classes = [IsAuthenticated]
    queryset = MailMessage.objects.none()
    serializer_class = MailMessageSerializer
    batch_name = "MailMessage"
    batch_actions = {
        "edit": MessageBatchEditSerializer,
        "delete": MessageBatchDeleteSerializer,
        "archive": None,
        "spam": None,
        "not_spam": None,
        "add_label": MessageBatchLabelSerializer,
        "remove_label": MessageBatchLabelSerializer,
    }
    atomic = False

    def get_queryset(self):
        # Notifications are settled for the owner; no action reads the bodies.
        return (
            live_messages(self.request.user)
            .select_related("account__owner", "folder")
            .defer("body_text", "body_html")
        )

    def _answer(self, asked, *outcomes):
        """The changed rows, in the order they were asked in.

        A message a server refused one part of the request for is left out,
        whatever else changed on it. A message deleted for good, or moved on
        a server that does not say where the copy went, is retired here and
        is answered as it was: left out, it would read like a refused one.
        """
        changed = {m.pk for outcome in outcomes for m in outcome.changed}
        changed -= {m.pk for outcome in outcomes for m in outcome.refused}
        rows = message_rows(user_messages(self.request.user)).filter(pk__in=changed)
        found = {row.pk: row for row in rows}
        return [found[message.pk] for message in asked if message.pk in found]

    def perform_edit(self, messages, data):
        # Flags before the move: a message the move retires here has taken
        # them on its server by then, and its copy carries them.
        outcomes = [
            bulk_triage.flag_messages(messages, field, data[field])
            for field in ("is_read", "is_starred")
            if field in data
        ]
        if "folder" in data:
            outcomes.append(bulk_triage.move_messages(messages, data["folder"]))
        return self._answer(messages, *outcomes)

    def _file(self, messages, filing):
        return self._answer(messages, bulk_triage.file_messages(messages, filing))

    def perform_delete(self, messages, data):
        # `data` may be missing altogether.
        expunge = not data.get("trash_only", False)
        return self._answer(messages, bulk_triage.delete_messages(messages, expunge))

    def perform_archive(self, messages, data):
        return self._file(messages, "archive")

    def perform_spam(self, messages, data):
        return self._file(messages, "spam")

    def perform_not_spam(self, messages, data):
        return self._file(messages, "not_spam")

    def perform_add_label(self, messages, data):
        changed = bulk_triage.label_messages(messages, data["label"], attached=True)
        return self._answer(messages, changed)

    def perform_remove_label(self, messages, data):
        changed = bulk_triage.label_messages(messages, data["label"], attached=False)
        return self._answer(messages, changed)


class _MessageView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailMessage.objects.none()
    lookup_field = "uuid"

    def get_queryset(self):
        return live_messages(self.request.user).select_related("account", "folder")


@extend_schema(tags=["Mail - Messages"])
class MailMessageBodyView(_MessageView):
    serializer_class = MessageBodySerializer

    def get_queryset(self):
        return super().get_queryset().prefetch_related("attachments")

    @extend_schema(summary="Get the body of a message, cleaned for display")
    def get(self, request, uuid):
        body = rendered_body(self.get_object())
        return Response(
            self.get_serializer(body).data,
            headers={"Cache-Control": "private, no-store"},
        )


def _fetch_original(message, headers_only):
    """The server's copy of *message*."""
    from ..services.imap_messages import fetch_original

    try:
        return fetch_original(message.account, message, headers_only=headers_only)
    except LookupError:
        raise NotFound(_("The server no longer has this message")) from None
    except Exception as error:
        logger.warning(
            "IMAP fetch of the original failed for message %s: %s",
            message.uuid,
            scrub(error),
        )
        raise BadGateway(_("Failed to fetch the message from the server")) from None


# What a file name may not hold on Windows, macOS or Linux.
_FILENAME_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


def eml_filename(subject):
    stem = " ".join(_FILENAME_UNSAFE.sub(" ", subject or "").split())
    stem = stem.strip(".")[:100].strip()
    return f"{stem or 'message'}.eml"


@extend_schema(tags=["Mail - Messages"])
class MailMessageDownloadView(_MessageView):
    @extend_schema(
        summary="Download a message as the server stores it",
        description="An `.eml` file, fetched from the server of its account.",
        responses=_BYTES,
    )
    def get(self, request, uuid):
        message = self.get_object()
        raw = _fetch_original(message, headers_only=False)
        response = HttpResponse(raw, content_type=EML_CONTENT_TYPE)
        response["Content-Disposition"] = content_disposition_header(
            True, eml_filename(message.subject)
        )
        response["Cache-Control"] = "private, no-store"
        return protect_stored_content(response, EML_CONTENT_TYPE)


@extend_schema(tags=["Mail - Messages"])
class MailMessageHeadersView(_MessageView):
    serializer_class = MessageHeadersSerializer

    @extend_schema(summary="Get the headers of a message, as the server stores them")
    def get(self, request, uuid):
        raw = _fetch_original(self.get_object(), headers_only=True)
        headers = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        return Response(
            self.get_serializer({"headers": headers}).data,
            headers={"Cache-Control": "private, no-store"},
        )
