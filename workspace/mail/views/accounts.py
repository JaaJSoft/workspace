import logging

from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.generics import (
    GenericAPIView,
    ListCreateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict, RemoteRefused
from workspace.common.logging import scrub
from workspace.common.task_priority import INTERACTIVE_PRIORITY

from ..models import MailAccount
from ..queries import user_accounts
from ..serializers import (
    AutodiscoverRequestSerializer,
    MailAccountSerializer,
    MailServersSerializer,
    OAuthProviderSerializer,
)
from ..services.accounts import (
    ConnectionRefused,
    check_account,
    create_account,
    delete_account,
    update_account,
)
from ..services.autodiscover import discover
from ..services.oauth2 import get_available_providers

logger = logging.getLogger(__name__)


class QueueUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "queue_unavailable"


@extend_schema(tags=["Mail - Accounts"])
class MailAutodiscoverView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Look up the mail servers of an email address",
        description=(
            "What the domain publishes, under the names an account takes "
            "them. A domain that publishes nothing answers every setting null."
        ),
        request=AutodiscoverRequestSerializer,
        responses=MailServersSerializer,
    )
    def post(self, request):
        body = AutodiscoverRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        domain = body.validated_data["email"].rsplit("@", 1)[1]
        servers = discover(domain)
        if servers is None:
            logger.info("Autodiscover found nothing for domain %s", scrub(domain))
            found = dict.fromkeys(MailServersSerializer().fields)
        else:
            found = {
                "imap_host": servers.imap.host,
                "imap_port": servers.imap.port,
                "has_imap_ssl": servers.imap.security == "ssl",
                "smtp_host": servers.smtp.host,
                "smtp_port": servers.smtp.port,
                "has_smtp_starttls": servers.smtp.security == "starttls",
            }
        return Response(MailServersSerializer(found).data)


@extend_schema(tags=["Mail - Accounts"])
class OAuthProviderListView(APIView):
    """The providers an account can be connected through by signing in at
    theirs, which a browser does from the mail page."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="List the sign-in providers this server offers",
        responses=OAuthProviderSerializer(many=True),
    )
    def get(self, request):
        providers = get_available_providers()
        return Response(OAuthProviderSerializer(providers, many=True).data)


@extend_schema(tags=["Mail - Accounts"])
@extend_schema_view(
    get=extend_schema(summary="List the caller's mail accounts"),
    post=extend_schema(
        summary="Add a mail account",
        description=(
            "Tried on its IMAP and SMTP servers first: one that does not let "
            "it in answers 400, and nothing is saved."
        ),
    ),
)
class MailAccountListView(ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailAccount.objects.none()
    serializer_class = MailAccountSerializer
    pagination_class = None

    def get_queryset(self):
        return user_accounts(self.request.user)

    def perform_create(self, serializer):
        try:
            serializer.instance = create_account(
                self.request.user, serializer.validated_data
            )
        except ConnectionRefused as refusal:
            raise RemoteRefused(refusal.user_message) from refusal


@extend_schema(tags=["Mail - Accounts"])
@extend_schema_view(
    get=extend_schema(summary="Get a mail account"),
    patch=extend_schema(
        summary="Change a mail account",
        description=(
            "A change to its servers, username or password is tried on them "
            "first: one that does not let the account in answers 400, and "
            "nothing is saved."
        ),
    ),
    delete=extend_schema(
        summary="Remove a mail account",
        description="With what is kept of it here. The server keeps its own.",
    ),
)
class MailAccountDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailAccount.objects.none()
    serializer_class = MailAccountSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return user_accounts(self.request.user)

    def perform_update(self, serializer):
        try:
            update_account(serializer.instance, serializer.validated_data)
        except ConnectionRefused as refusal:
            raise RemoteRefused(refusal.user_message) from refusal

    def perform_destroy(self, instance):
        delete_account(instance)


class _AccountActionView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailAccount.objects.none()
    serializer_class = MailAccountSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_accounts(self.request.user)


@extend_schema(tags=["Mail - Accounts"])
class MailAccountTestView(_AccountActionView):
    @extend_schema(
        summary="Try an account on its IMAP and SMTP servers",
        description=(
            "Answers the account once both were tried, whatever they said: "
            "`imap_error` and `smtp_error` carry what each refused, null for "
            "a server that let the account in."
        ),
        request=None,
        responses=MailAccountSerializer,
    )
    def post(self, request, uuid):
        account = check_account(self.get_object())
        return Response(self.get_serializer(account).data)


@extend_schema(tags=["Mail - Accounts"])
class MailAccountSyncView(_AccountActionView):
    @extend_schema(
        summary="Wake the sync of a mail account",
        description=(
            "Answers 202 once the sync is queued. It is over when the "
            "account's `updated_at` has moved; `last_sync_at` and "
            "`last_sync_error` then carry its outcome."
        ),
        request=None,
        responses={202: None},
    )
    def post(self, request, uuid):
        account = self.get_object()
        if not account.is_active:
            raise Conflict(_("Account is inactive"))

        from ..tasks import sync_single_account

        try:
            sync_single_account.apply_async(
                args=[str(account.uuid)], priority=INTERACTIVE_PRIORITY
            )
        except Exception:
            logger.exception("Failed to queue sync for %s", scrub(account.email))
            raise QueueUnavailable(_("Sync could not be queued")) from None
        return Response(status=status.HTTP_202_ACCEPTED)
