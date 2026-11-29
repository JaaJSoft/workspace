"""The filters of the module's lists."""

from django import forms
from django.db.models import Q
from django_filters import rest_framework as filters

from workspace.common.datetimes import local_date_range
from workspace.common.filters import (
    BooleanFilter,
    KeyFilter,
    MultiValueFilter,
    OrderingFilter,
    TextSearchFilter,
)

from .models import Conversation, Message, MessageAttachment
from .services.message_search import fts_messages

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
ATTACHMENT_TYPES = (("media", "media"), ("file", "file"))


class ConversationFilter(filters.FilterSet):
    q = TextSearchFilter(fields=("title", "description"))
    kind = MultiValueFilter(child=forms.ChoiceField(choices=Conversation.Kind.choices))
    pinned = BooleanFilter(
        method="by_pin", help_text="Whether the caller pinned the conversation."
    )

    class Meta:
        model = Conversation
        fields = []

    def by_pin(self, queryset, name, value):
        pinned = Q(pins__owner=self.request.user)
        return queryset.filter(pinned) if value else queryset.exclude(pinned)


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
        child=forms.ChoiceField(choices=ATTACHMENT_TYPES),
        method="by_attachment_type",
        help_text=(
            "The messages holding an attachment of that kind: `media` for "
            "images and videos, `file` for the rest."
        ),
    )
    pinned = BooleanFilter(
        field_name="pinned_in", lookup_expr="isnull", exclude=True, distinct=True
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
    ordering = OrderingFilter(fields={"created_at": "created_at"}, tie_break=("uuid",))

    class Meta:
        model = Message
        fields = []

    def from_day(self, queryset, name, day):
        start, _end = local_date_range(day, day)
        return queryset.filter(created_at__gte=start)

    def to_day(self, queryset, name, day):
        _start, end = local_date_range(day, day)
        return queryset.filter(created_at__lt=end)

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        found = fts_messages(queryset.filter(deleted_at__isnull=True), value)
        return found.order_by("-search_rank", "-created_at", "-uuid")

    def by_attachment_type(self, queryset, name, values):
        held = MessageAttachment.objects.all()
        if set(values) == {"media"}:
            held = held.filter(MEDIA)
        elif set(values) == {"file"}:
            held = held.exclude(MEDIA)
        return queryset.filter(pk__in=held.values("message_id"))


class AttachmentFilter(filters.FilterSet):
    type = MultiValueFilter(
        child=forms.ChoiceField(choices=ATTACHMENT_TYPES),
        method="by_type",
        help_text="`media` for images and videos, `file` for the rest.",
    )

    class Meta:
        model = MessageAttachment
        fields = []

    def by_type(self, queryset, name, values):
        if set(values) == {"media"}:
            return queryset.filter(MEDIA)
        if set(values) == {"file"}:
            return queryset.exclude(MEDIA)
        return queryset
