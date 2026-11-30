from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import serializers
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated

from workspace.common.views import LinkView

from ..models import MailTrustedSender
from ..queries import user_trusted_senders
from ..serializers import MailTrustedSenderSerializer
from ..services.trusted_senders import distrust_sender, trust_sender

EMAIL = serializers.CharField(max_length=254)


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    get=extend_schema(
        summary="List the senders whose remote images load without asking"
    )
)
class MailTrustedSenderListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailTrustedSender.objects.none()
    serializer_class = MailTrustedSenderSerializer

    def get_queryset(self):
        return user_trusted_senders(self.request.user).order_by("email")


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    put=extend_schema(summary="Trust a sender"),
    delete=extend_schema(summary="Stop trusting a sender"),
)
class MailTrustedSenderView(LinkView):
    """Remote images are blocked by default: loading one tells the sender
    when, and from where, the message was read."""

    permission_classes = [IsAuthenticated]
    queryset = MailTrustedSender.objects.none()

    def get_object(self):
        try:
            return EMAIL.run_validation(self.kwargs["email"])
        except serializers.ValidationError as refusal:
            raise serializers.ValidationError({"email": refusal.detail}) from None

    def perform_link(self, email, data):
        trust_sender(self.request.user, email)

    def perform_unlink(self, email):
        distrust_sender(self.request.user, email)
