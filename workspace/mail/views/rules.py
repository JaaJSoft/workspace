import logging

from django.db import transaction
from django.db.models import Max
from django.http import Http404
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.common.serializers import unreachable
from workspace.common.views import ReorderView

from ..filters import RuleFilter
from ..models import MailAccount, MailRule, MailRuleLog
from ..queries import reachable_message, user_rule_logs, user_rules
from ..serializers import (
    MailRuleApplyResultSerializer,
    MailRuleApplySerializer,
    MailRuleLogSerializer,
    MailRuleSerializer,
    MailRuleTestResultSerializer,
    MailRuleTestSerializer,
)
from ..services.rules.conditions import evaluate_node
from ..services.rules.engine import apply_rule_to_folder
from ..services.rules.schema import SchemaError, parse_conditions
from .context import write_columns

logger = logging.getLogger(__name__)


def _lock_rule_order(account_id):
    """Queue on the account's row, inside the caller's transaction: whoever
    reads or writes the positions of its rules sees the last one's."""
    list(MailAccount.objects.select_for_update().filter(pk=account_id))


def _rules(user):
    return (
        user_rules(user)
        .select_related("account")
        .order_by("account__email", "position", "created_at", "uuid")
    )


@extend_schema(tags=["Mail - Rules"])
@extend_schema_view(
    get=extend_schema(
        summary="List the rules of the caller's accounts",
        description="In the order each account runs them.",
    ),
    post=extend_schema(
        summary="Create a rule", description="It runs after the others of its account."
    ),
)
class MailRuleListView(ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailRule.objects.none()
    serializer_class = MailRuleSerializer
    filterset_class = RuleFilter
    pagination_class = None

    def get_queryset(self):
        return _rules(self.request.user)

    def perform_create(self, serializer):
        account = serializer.validated_data["account"]
        with transaction.atomic():
            _lock_rule_order(account.pk)
            # After the others, whose positions have gaps once one is deleted.
            last = MailRule.objects.filter(account=account).aggregate(
                last=Max("position")
            )["last"]
            serializer.save(position=0 if last is None else last + 1)


@extend_schema(tags=["Mail - Rules"])
@extend_schema_view(
    get=extend_schema(summary="Get a rule"),
    patch=extend_schema(summary="Change a rule"),
    delete=extend_schema(summary="Delete a rule"),
)
class MailRuleDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailRule.objects.none()
    serializer_class = MailRuleSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _rules(self.request.user)

    def perform_update(self, serializer):
        write_columns(serializer.instance, serializer.validated_data)


@extend_schema(tags=["Mail - Rules"])
@extend_schema_view(
    post=extend_schema(
        summary="Reorder the rules of an account",
        description="Every rule of one account, in the order to run them.",
    )
)
class MailRuleReorderView(ReorderView):
    permission_classes = [IsAuthenticated]
    queryset = MailRule.objects.none()

    def get_queryset(self):
        return user_rules(self.request.user)

    def perform_reorder(self, rules, data):
        accounts = {rule.account_id for rule in rules}
        whole = len(accounts) == 1
        if whole:
            _lock_rule_order(*accounts)
            whole = (
                len(rules) == MailRule.objects.filter(account_id__in=accounts).count()
            )
        if not whole:
            raise ValidationError(
                {"uuids": [_("Name every rule of one account, in the order to keep.")]}
            )
        for position, rule in enumerate(rules):
            rule.position = position
        MailRule.objects.bulk_update(rules, ["position"])


@extend_schema(tags=["Mail - Rules"])
class MailRuleTestView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = MailRuleTestSerializer

    @extend_schema(
        summary="Try conditions on a message",
        description="Those of a rule, or the ones given. Nothing is applied.",
        responses=MailRuleTestResultSerializer,
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data

        message = reachable_message(request.user, data["message"])
        if message is None:
            raise unreachable("message")
        if "rule" in data:
            rule = user_rules(request.user).filter(pk=data["rule"]).first()
            if rule is None:
                raise unreachable("rule")
            conditions = rule.conditions
        else:
            conditions = data["conditions"]

        try:
            matched = evaluate_node(parse_conditions(conditions), message)
        except SchemaError:
            # The parser's own words would expose its internals.
            raise ValidationError(
                {"conditions": [_("Invalid conditions payload.")]}
            ) from None
        return Response(MailRuleTestResultSerializer({"is_match": matched}).data)


@extend_schema(tags=["Mail - Rules"])
class MailRuleApplyView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailRule.objects.none()
    serializer_class = MailRuleApplySerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_rules(self.request.user).select_related("account")

    @extend_schema(
        summary="Run a rule on the messages of a folder",
        description=(
            "On the most recent ones, whether the rule is enabled or not. "
            "With `is_dry_run`, only counts what it would match."
        ),
        responses=MailRuleApplyResultSerializer,
    )
    def post(self, request, uuid):
        rule = self.get_object()
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        folder = body.validated_data["folder"]
        # A folder of another account answers like one that is not there.
        if folder.account_id != rule.account_id:
            raise unreachable("folder")
        result = apply_rule_to_folder(
            rule, folder, dry_run=body.validated_data["is_dry_run"]
        )
        return Response(MailRuleApplyResultSerializer(result).data)


@extend_schema(tags=["Mail - Rules"])
@extend_schema_view(
    get=extend_schema(
        summary="List what a rule did", description="The most recent run first."
    )
)
class MailRuleLogListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailRuleLog.objects.none()
    serializer_class = MailRuleLogSerializer

    def get_queryset(self):
        rule = self.kwargs["rule_uuid"]
        if not user_rules(self.request.user).filter(pk=rule).exists():
            raise Http404
        return (
            user_rule_logs(self.request.user)
            .filter(rule_id=rule)
            .select_related("message")
            .order_by("-created_at", "-uuid")
        )
