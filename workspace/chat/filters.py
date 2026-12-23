"""The filters of the module's lists."""

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Exists, F, OuterRef, Q
from django_filters import rest_framework as filters

from workspace.common.datetimes import local_date_range
from workspace.common.filters import (
    BooleanFilter,
    KeyFilter,
    MultiValueFilter,
    OrderingFilter,
)
from workspace.users.services.settings import get_user_timezone

from .models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
    PinnedMessage,
)
from .services.conversations import held_by, members_named
from .services.message_search import fts_messages

User = get_user_model()

# What the media grid shows: images and videos. The indexed category column
# decides, with a mime-prefix fallback only for rows that predate category
# detection. A voice message is a video container by detection and only its
# pin says otherwise, so it is left out: the grid would draw it as a black
# video tile.
MEDIA = (
    Q(category__in=("image", "video"))
    | Q(category="unknown", mime_type__startswith="image/")
    | Q(category="unknown", mime_type__startswith="video/")
) & ~Q(viewer="audio")
IMAGE = Q(category="image") | Q(category="unknown", mime_type__startswith="image/")
ATTACHMENT_TYPES = {"image": IMAGE, "media": MEDIA, "file": ~MEDIA}
ATTACHMENT_TYPES_HELP = (
    "`image` for images, `media` for images and videos, `file` for the rest."
)


def _of_types(values):
    condition = Q()
    for value in values:
        condition |= ATTACHMENT_TYPES[value]
    return condition


def _attachment_type_field():
    return forms.ChoiceField(choices=[(name, name) for name in ATTACHMENT_TYPES])


class _MemberFilter(MultiValueFilter):
    def condition(self, values):
        return Q(held_by(values))


class _MemberKeyFilter(KeyFilter):
    def condition(self, values):
        return Q(held_by(User.objects.filter(super().condition(values)).values("pk")))


class ConversationFilter(filters.FilterSet):
    q = filters.CharFilter(
        method="search",
        help_text=(
            "Text of the title or the description, or of the name of the "
            "other person of a direct message."
        ),
    )
    kind = MultiValueFilter(child=forms.ChoiceField(choices=Conversation.Kind.choices))
    member = _MemberFilter(
        child=forms.IntegerField(),
        allow_me=True,
        help_text=(
            "The conversations that person is in, along with the caller. A "
            "direct message counts even when they left it."
        ),
    )
    member_username = _MemberKeyFilter(field_name="username")
    pinned = BooleanFilter(
        method="by_pin", help_text="Whether the caller pinned the conversation."
    )
    has_unread = BooleanFilter(
        method="by_unread",
        help_text="Whether the caller has unread messages in the conversation.",
    )
    ordering = OrderingFilter(
        fields={"updated_at": "updated_at", "pin_position": "pin_position"},
        tie_break=("-updated_at", "-uuid"),
        help_text="`pin_position` is the order the caller keeps their pins in.",
    )

    class Meta:
        model = Conversation
        fields = []

    def search(self, queryset, name, value):
        # A direct message has no title: it is found by who it is with.
        named = members_named(value, self.request.user).filter(
            conversation=OuterRef("pk")
        )
        return queryset.filter(
            Q(title__ficontains=value)
            | Q(description__ficontains=value)
            | (Q(kind=Conversation.Kind.DM) & Exists(named))
        )

    def by_pin(self, queryset, name, value):
        pinned = Q(pins__owner=self.request.user)
        return queryset.filter(pinned) if value else queryset.exclude(pinned)

    def by_unread(self, queryset, name, value):
        unread = Exists(
            ConversationMember.objects.filter(
                conversation=OuterRef("pk"),
                user=self.request.user,
                left_at__isnull=True,
                unread_count__gt=0,
            )
        )
        return queryset.filter(unread) if value else queryset.exclude(unread)


class MessageFilter(filters.FilterSet):
    q = filters.CharFilter(
        method="search",
        help_text=(
            "Text the message holds. The best matches come first, and deleted "
            "messages are left out."
        ),
    )
    author = MultiValueFilter(child=forms.IntegerField(), allow_me=True)
    author_username = KeyFilter(field_name="author__username")
    # Two filters rather than a range: a day that cannot be read is refused
    # under the parameter that held it.
    created_after = filters.DateFilter(
        method="from_day", help_text="Sent that day or later, in the caller's timezone."
    )
    created_before = filters.DateFilter(
        method="to_day", help_text="Sent that day or earlier, in the caller's timezone."
    )
    has_attachments = BooleanFilter(
        field_name="attachments", lookup_expr="isnull", exclude=True, distinct=True
    )
    attachment_type = MultiValueFilter(
        child=_attachment_type_field(),
        method="by_attachment_type",
        help_text=(
            f"The messages holding an attachment of that kind: {ATTACHMENT_TYPES_HELP}"
        ),
    )
    pinned = BooleanFilter(
        method="by_pin", help_text="Whether the message is pinned in its conversation."
    )
    deleted = BooleanFilter(
        field_name="deleted_at",
        lookup_expr="isnull",
        exclude=True,
        help_text="`false` leaves out what is left of the deleted messages.",
    )
    thread_root = MultiValueFilter(
        child=forms.UUIDField(),
        allow_none=True,
        help_text=(
            "The replies of that thread; `none` for the messages outside any thread."
        ),
    )
    ordering = OrderingFilter(
        fields={"created_at": "created_at", "pinned_at": "pinned_in__created_at"},
        tie_break=("uuid",),
    )

    class Meta:
        model = Message
        fields = []

    def _day(self, day):
        # The caller's own zone, whatever zone is active when the filter runs.
        return local_date_range(day, day, get_user_timezone(self.request.user))

    def from_day(self, queryset, name, day):
        start, _end = self._day(day)
        return queryset.filter(created_at__gte=start)

    def to_day(self, queryset, name, day):
        _start, end = self._day(day)
        return queryset.filter(created_at__lt=end)

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        found = fts_messages(queryset.filter(deleted_at__isnull=True), value)
        return found.order_by("-search_rank", "-created_at", "-uuid")

    def by_pin(self, queryset, name, value):
        if not value:
            return queryset.filter(
                ~Exists(PinnedMessage.objects.filter(message=OuterRef("pk")))
            )
        # Always true of a pin, and what lets the database start from the
        # conversation's pins rather than walk every one of its messages.
        return queryset.filter(pinned_in__conversation=F("conversation"))

    def by_attachment_type(self, queryset, name, values):
        held = MessageAttachment.objects.filter(
            _of_types(values), message=OuterRef("pk")
        )
        return queryset.filter(Exists(held))


class AttachmentFilter(filters.FilterSet):
    type = MultiValueFilter(
        child=_attachment_type_field(),
        method="by_type",
        help_text=ATTACHMENT_TYPES_HELP,
    )

    class Meta:
        model = MessageAttachment
        fields = []

    def by_type(self, queryset, name, values):
        return queryset.filter(_of_types(values))
