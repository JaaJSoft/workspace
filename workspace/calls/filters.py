"""The filters of the module's lists."""

from django import forms
from django_filters import rest_framework as filters

from workspace.common.filters import MultiValueFilter

from .models import Call


class CallFilter(filters.FilterSet):
    source = MultiValueFilter(
        field_name="source_uuid",
        child=forms.UUIDField(),
        help_text="The uuid of what the call belongs to.",
    )

    class Meta:
        model = Call
        fields = []
