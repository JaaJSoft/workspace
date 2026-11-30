import logging

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.common.closing import close_all
from workspace.common.exceptions import BadGateway, Conflict
from workspace.common.logging import scrub

from ..models import MailFolder, MailMessage
from ..queries import live_messages, message_rows
from ..serializers import (
    ComposePrefillSerializer,
    ComposeQuerySerializer,
    DraftSaveSerializer,
    MailMessageSerializer,
    SendEmailSerializer,
)

logger = logging.getLogger(__name__)


def _outgoing_attachments(user, uploads=(), files=(), attachments=()):
    """The attachments of an outgoing message, and the handles to close after.

    *files* name Files nodes, *attachments* the attachments of the user's
    stored messages. Either list is all or nothing: one identifier the user
    cannot reach refuses its field with the answer an unknown one gets. Every
    opened handle is closed before a refusal is raised.
    """
    from workspace.files.queries import resolve_accessible_files

    from ..queries import resolve_reachable_attachments

    own_files = resolve_accessible_files(user, files)
    if own_files is None:
        raise ValidationError(
            {"files": [_("One or more workspace files not found or not accessible.")]}
        )
    stored = resolve_reachable_attachments(user, attachments)
    if stored is None:
        raise ValidationError(
            {"attachments": [_("One or more attachments not found.")]}
        )

    sources = [(item.name, item.mime_type, item.content) for item in own_files] + [
        (item.filename, item.content_type, item.content) for item in stored
    ]
    total_size = (
        sum(upload.size for upload in uploads)
        + sum(item.size or 0 for item in own_files)
        + sum(item.size or 0 for item in stored)
    )
    if total_size > settings.MAIL_MAX_ATTACHMENTS_SIZE:
        limit_mb = settings.MAIL_MAX_ATTACHMENTS_SIZE / (1024 * 1024)
        raise ValidationError(
            {
                "detail": _("Attachments are limited to %(limit)s MB per email.")
                % {"limit": f"{limit_mb:g}"}
            }
        )

    handles = []
    for name, content_type, content in sources:
        try:
            handle = content.open("rb")
        except FileNotFoundError, OSError:
            close_all(handles)
            raise ValidationError(
                {
                    "detail": _('File "%(name)s" content is unavailable.')
                    % {"name": name}
                }
            ) from None
        handle.name = name
        handle.content_type = content_type
        handles.append(handle)
    return [*uploads, *handles], handles


class _ComposeView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]


@extend_schema(tags=["Mail - Messages"])
class MailSendView(_ComposeView):
    serializer_class = SendEmailSerializer

    @extend_schema(
        summary="Send a message",
        description=(
            "Answers 204 once the server of the account took it. The copy "
            "kept in the Sent folder arrives with the next sync; one that "
            "did not land there is not a failed send."
        ),
        responses={204: None},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        account = data["account"]

        from ..services.sending import deliver_email

        attachments, handles = _outgoing_attachments(
            request.user,
            uploads=data.get("file", []),
            files=data["files"],
            attachments=data["attachments"],
        )
        try:
            deliver_email(
                account=account,
                to=data["to"],
                subject=data["subject"],
                body_html=data["body_html"],
                body_text=data["body_text"],
                cc=data["cc"],
                bcc=data["bcc"],
                reply_to=data["reply_to"],
                attachments=attachments,
                reply_message_id=data["in_reply_to"],
            )
        except Exception as error:
            # logger.error and scrub() rather than logger.exception: the
            # traceback would carry what the server answered, raw.
            logger.error(
                "Failed to send email from %s: %s",
                scrub(account.email),
                scrub(str(error)),
            )
            raise BadGateway(_("Failed to send email")) from None
        finally:
            close_all(handles)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Mail - Messages"])
class MailDraftListView(_ComposeView):
    serializer_class = DraftSaveSerializer

    @extend_schema(
        summary="Save a draft",
        description=(
            "In the Drafts folder of the account. `replaces` names an earlier "
            "draft this one supersedes: a server cannot edit a message, so "
            "the answer is another message, with its own uuid."
        ),
        responses={201: MailMessageSerializer},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        account = data["account"]

        from ..services.drafts import save_composed_draft

        attachments, handles = _outgoing_attachments(
            request.user, attachments=data["attachments"]
        )
        failed = BadGateway(_("Failed to save draft"))
        try:
            draft = save_composed_draft(
                account,
                to=data["to"],
                subject=data["subject"],
                body_html=data["body_html"],
                body_text=data["body_text"],
                cc=data["cc"],
                bcc=data["bcc"],
                reply_to=data["reply_to"],
                attachments=attachments,
                reply_message_id=data["in_reply_to"],
                replace_draft_uuid=data["replaces"],
            )
        except Exception as error:
            logger.error(
                "Failed to save draft for %s: %s",
                scrub(account.email),
                scrub(str(error)),
            )
            raise failed from None
        finally:
            close_all(handles)
        # No Drafts folder on the account, or the server refused the copy.
        if draft is None:
            raise failed
        row = message_rows(MailMessage.objects.filter(pk=draft.pk)).get()
        return Response(
            MailMessageSerializer(row, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Mail - Messages"])
class MailDraftDetailView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailMessage.objects.none()
    lookup_field = "uuid"

    def get_queryset(self):
        # A message filed anywhere else is no draft: deleting it here would
        # take it off its server for good, past the Trash.
        return (
            live_messages(self.request.user)
            .filter(folder__folder_type=MailFolder.FolderType.DRAFTS)
            .select_related("account", "folder")
        )

    @extend_schema(
        summary="Delete a draft",
        description=(
            "For good: a draft does not go through the Trash. A message that "
            "is not in a Drafts folder answers like one that does not exist."
        ),
        responses={204: None},
    )
    def delete(self, request, uuid):
        draft = self.get_object()

        from ..services.counts import refresh_folder_counts
        from ..services.imap_messages import delete_draft

        try:
            delete_draft(draft.account, draft)
        except Exception as error:
            logger.warning(
                "Failed to delete draft on IMAP for %s: %s",
                draft.uuid,
                scrub(str(error)),
            )
            # The draft is retired here all the same, so its author sees it
            # go: delete_draft never reached that write. The next sync brings
            # it back if the server still has it.
            if draft.deleted_at is None:
                draft.deleted_at = timezone.now()
                draft.save(update_fields=["deleted_at", "updated_at"])
        refresh_folder_counts(draft.folder)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Mail - Messages"])
class MailComposePrefillView(GenericAPIView):
    """What the compose dialog opens with to answer or forward a message, or
    to go on with a draft of the Drafts folder."""

    permission_classes = [IsAuthenticated]
    queryset = MailMessage.objects.none()
    serializer_class = ComposePrefillSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return live_messages(self.request.user).select_related("account", "folder")

    @extend_schema(
        summary="Prefill a reply, a reply to all, a forward or a resumed draft",
        parameters=[ComposeQuerySerializer],
    )
    def get(self, request, uuid):
        from ..services.compose import build_draft, build_forward, build_reply

        query = ComposeQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        mode = query.validated_data["mode"]
        message = self.get_object()

        if mode == "draft":
            if message.folder.folder_type != MailFolder.FolderType.DRAFTS:
                raise Conflict(_("Only a message of the Drafts folder can be edited."))
            prefill = build_draft(message)
        elif mode == "forward":
            prefill = build_forward(message, request.user)
        else:
            prefill = build_reply(message, request.user, reply_all=mode == "reply_all")
        return Response(
            self.get_serializer(prefill).data,
            headers={"Cache-Control": "private, no-store"},
        )
