import logging

from django.db import transaction
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.generics import DestroyAPIView
from rest_framework.permissions import IsAuthenticated

from ..models import MailExtraction
from ..queries import user_extractions
from ..serializers import MailExtractionSerializer

logger = logging.getLogger(__name__)


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    delete=extend_schema(
        summary="Dismiss what was extracted from a message",
        description=(
            "The event it produced is deleted with it. Dismissing again "
            "changes nothing."
        ),
    )
)
class ExtractionDetailView(DestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailExtraction.objects.none()
    serializer_class = MailExtractionSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_extractions(self.request.user).select_related(
            "mail_message__account"
        )

    def perform_destroy(self, extraction):
        with transaction.atomic():
            if extraction.status != MailExtraction.Status.DISMISSED:
                extraction.status = MailExtraction.Status.DISMISSED
                extraction.save(update_fields=["status"])
            target = extraction.target
            if extraction.kind == MailExtraction.Kind.EVENT and target is not None:
                target.delete()
