import logging

from django.http import Http404
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.generics import ListCreateAPIView, RetrieveUpdateDestroyAPIView
from rest_framework.permissions import IsAuthenticated

from workspace.common.views import LinkView, taken_value_refused

from ..filters import LabelFilter
from ..models import MailLabel
from ..queries import reachable_message, user_labels
from ..serializers import MailLabelSerializer
from ..services.triage import set_label
from .context import write_columns

logger = logging.getLogger(__name__)


def _name_taken():
    """Refuse a label whose name another request took after the check."""
    return taken_value_refused(
        "name", _("A label with this name already exists for this account.")
    )


def _labels(user):
    return (
        user_labels(user)
        .select_related("account")
        .order_by("account__email", "position", "name")
    )


@extend_schema(tags=["Mail - Folders & Labels"])
@extend_schema_view(
    get=extend_schema(summary="List the labels of the caller's accounts"),
    post=extend_schema(summary="Create a label"),
)
class MailLabelListView(ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailLabel.objects.none()
    serializer_class = MailLabelSerializer
    filterset_class = LabelFilter
    pagination_class = None

    def get_queryset(self):
        return _labels(self.request.user)

    def perform_create(self, serializer):
        with _name_taken():
            serializer.save()


@extend_schema(tags=["Mail - Folders & Labels"])
@extend_schema_view(
    get=extend_schema(summary="Get a label"),
    patch=extend_schema(summary="Change a label"),
    delete=extend_schema(
        summary="Delete a label", description="Taken off every message that held it."
    ),
)
class MailLabelDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailLabel.objects.none()
    serializer_class = MailLabelSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _labels(self.request.user)

    def perform_update(self, serializer):
        with _name_taken():
            write_columns(serializer.instance, serializer.validated_data)


@extend_schema(tags=["Mail - Folders & Labels"])
@extend_schema_view(
    put=extend_schema(
        summary="Put a label on a message",
        description="A label of the message's own account.",
    ),
    delete=extend_schema(summary="Take a label off a message"),
)
class MailMessageLabelView(LinkView):
    permission_classes = [IsAuthenticated]
    queryset = MailLabel.objects.none()

    def get_object(self):
        """The message and the label the path names, of one account: a label
        of another account answers like one that does not exist."""
        message = reachable_message(self.request.user, self.kwargs["message_uuid"])
        if message is None:
            raise Http404
        label = (
            user_labels(self.request.user)
            .filter(pk=self.kwargs["uuid"], account_id=message.account_id)
            .first()
        )
        if label is None:
            raise Http404
        return message, label

    def perform_link(self, linked, data):
        set_label(*linked, attached=True)

    def perform_unlink(self, linked):
        set_label(*linked, attached=False)
