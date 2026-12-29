import logging

from django.conf import settings
from django.db import transaction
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

from ..models import MailDraft, MailFolder, MailMessage
from ..queries import live_messages, user_accounts
from ..serializers import (
    ComposePrefillSerializer,
    ComposeQuerySerializer,
    DraftSaveSerializer,
    DraftTakeOverSerializer,
    DraftUpdateSerializer,
    MailDraftSerializer,
    SendEmailSerializer,
)

logger = logging.getLogger(__name__)


def _attachment_sources(user, uploads=(), files=(), attachments=()):
    """The (name, content type, content) of each attachment of an outgoing
    message, once the caller is known to reach them all within the size limit.

    *files* name Files nodes, *attachments* the attachments of the user's
    stored messages. Either list is all or nothing: one identifier the user
    cannot reach refuses its field with the answer an unknown one gets.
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
    return [(item.name, item.mime_type, item.content) for item in own_files] + [
        (item.filename, item.content_type, item.content) for item in stored
    ]


def _outgoing_attachments(user, uploads=(), files=(), attachments=()):
    """The attachments of an outgoing message, and the handles to close after.

    Refused as `_attachment_sources` refuses them. Every opened handle is
    closed before a refusal is raised.
    """
    sources = _attachment_sources(user, uploads, files, attachments)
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
            "did not land there is not a failed send. The 502 of a server that "
            "took the message and dropped the connection before confirming it "
            "says so: that message may have been sent."
        ),
        responses={204: None},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        account = data["account"]

        from ..services.sending import deliver_email
        from ..services.smtp import DeliveryUnknown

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
        except DeliveryUnknown as error:
            logger.error(
                "Unconfirmed email from %s: %s",
                scrub(account.email),
                scrub(str(error)),
            )
            raise BadGateway(
                _(
                    "The mail server did not confirm the message: it may have "
                    "been sent. Check before sending it again."
                )
            ) from None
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


_SAVE_QUEUED = (
    "Answers once the version is recorded, without waiting on the mail "
    "server: `status` follows the save, and `copy` names the message it left "
    "in the Drafts folder once it is there."
)


class _DraftView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    queryset = MailDraft.objects.none()

    def get_queryset(self):
        return MailDraft.objects.filter(
            account__in=user_accounts(self.request.user), discarded=False
        ).select_related("account", "copy")

    def _answer(self, draft, code):
        return Response(
            MailDraftSerializer(draft, context=self.get_serializer_context()).data,
            status=code,
        )


@extend_schema(tags=["Mail - Messages"])
class MailDraftListView(_DraftView):
    serializer_class = DraftSaveSerializer

    @extend_schema(
        summary="Start a draft",
        description=(
            "In the Drafts folder of the account. " + _SAVE_QUEUED + " A body "
            "holding `replaces` alone starts the draft that goes on with that "
            "stored draft and saves nothing: 201."
        ),
        responses={202: MailDraftSerializer, 201: MailDraftSerializer},
    )
    def post(self, request):
        from ..services import drafts

        if request.data and set(request.data.keys()) <= {"replaces"}:
            body = DraftTakeOverSerializer(
                data=request.data, context=self.get_serializer_context()
            )
            body.is_valid(raise_exception=True)
            draft = drafts.take_over(body.validated_data["replaces"])
            return self._answer(draft, status.HTTP_201_CREATED)

        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        account = data["account"]
        if drafts.drafts_folder(account) is None:
            raise Conflict(_("The account has no Drafts folder."))
        _attachment_sources(request.user, attachments=data["attachments"])

        stored = drafts.stored_draft(account, data["replaces"])
        superseded = (
            self.get_queryset().filter(uuid=data["supersedes"]).first()
            if data["supersedes"]
            else None
        )
        with transaction.atomic():
            draft = drafts.take_over(stored) if stored else drafts.start_draft(account)
            if superseded is not None and superseded != draft:
                MailDraft.objects.filter(pk=draft.pk).update(supersedes=superseded)
            draft = drafts.save_draft(draft, drafts.content_of(data))
        return self._answer(draft, status.HTTP_202_ACCEPTED)


@extend_schema(tags=["Mail - Messages"])
class MailDraftDetailView(_DraftView):
    serializer_class = DraftUpdateSerializer
    lookup_field = "uuid"

    @extend_schema(summary="Read a draft", responses={200: MailDraftSerializer})
    def get(self, request, uuid):
        return self._answer(self.get_object(), status.HTTP_200_OK)

    @extend_schema(
        summary="Save a draft again, whole",
        description=_SAVE_QUEUED,
        responses={202: MailDraftSerializer},
    )
    def put(self, request, uuid):
        return self._save(request, partial=False)

    @extend_schema(
        summary="Save a draft again, some fields changed",
        description=(
            _SAVE_QUEUED + " Answers 409 for a draft nothing was saved into "
            "yet: there is no version to change."
        ),
        responses={202: MailDraftSerializer},
    )
    def patch(self, request, uuid):
        return self._save(request, partial=True)

    def _save(self, request, partial):
        from ..services import drafts

        draft = self.get_object()
        context = {**self.get_serializer_context(), "draft": draft}
        body = self.get_serializer(data=request.data, partial=partial, context=context)
        body.is_valid(raise_exception=True)
        content = drafts.content_of(body.validated_data)
        if "attachments" in content:
            _attachment_sources(request.user, attachments=content["attachments"])
        with transaction.atomic():
            if partial:
                # Merged into the version current at the write, not the one
                # read before: two partial saves each keep the other's fields.
                draft = MailDraft.objects.select_for_update().get(pk=draft.pk)
                if draft.content is None:
                    raise Conflict(_("Nothing was saved into this draft yet."))
                content = {**draft.content, **content}
            draft = drafts.save_draft(draft, content)
        return self._answer(draft, status.HTTP_202_ACCEPTED)

    @extend_schema(
        summary="Delete a draft",
        description=(
            "With every copy of it, for good: a draft does not go through the "
            "Trash. The copies leave the Drafts folder at once and the mail "
            "server after any save still under way."
        ),
        responses={204: None},
    )
    def delete(self, request, uuid):
        from ..services.drafts import discard_draft

        discard_draft(self.get_object())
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
