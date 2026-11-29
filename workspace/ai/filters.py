"""The filters of the module's lists."""

from django import forms
from django_filters import rest_framework as filters

from workspace.common.filters import (
    KeyFilter,
    MultiValueFilter,
    OrderingFilter,
    TextSearchFilter,
)

from .models import AITask, UserMemory


class TaskFilter(filters.FilterSet):
    type = MultiValueFilter(
        field_name="task_type",
        child=forms.ChoiceField(choices=AITask.TaskType.choices),
    )
    status = MultiValueFilter(child=forms.ChoiceField(choices=AITask.Status.choices))
    ordering = OrderingFilter(
        fields={"created_at": "created_at", "completed_at": "completed_at"},
        tie_break=("-uuid",),
    )

    class Meta:
        model = AITask
        fields = []


class MemoryFilter(filters.FilterSet):
    q = TextSearchFilter(fields=("key", "content"))
    bot = MultiValueFilter(
        child=forms.IntegerField(),
        allow_me=True,
        help_text="The assistants whose memories to read.",
    )
    bot_username = KeyFilter(field_name="bot__username")

    class Meta:
        model = UserMemory
        fields = []
