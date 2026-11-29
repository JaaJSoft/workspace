"""The filters of the module's lists."""

from django import forms
from django_filters import rest_framework as filters

from workspace.common.filters import KeyFilter, MultiValueFilter, OrderingFilter

from .importers.base import importer_registry
from .models import ImportJob, ImportJobItem


def _types():
    return [(kind, kind) for kind in importer_registry.kinds()]


class JobFilter(filters.FilterSet):
    connection = MultiValueFilter(child=forms.UUIDField())
    connection_name = KeyFilter(field_name="connection__name")
    status = MultiValueFilter(child=forms.ChoiceField(choices=ImportJob.Status.choices))
    ordering = OrderingFilter(
        fields={"created_at": "created_at", "finished_at": "finished_at"},
        tie_break=("-uuid",),
    )

    class Meta:
        model = ImportJob
        fields = []


class JobItemFilter(filters.FilterSet):
    status = MultiValueFilter(
        child=forms.ChoiceField(choices=ImportJobItem.Status.choices)
    )
    type = MultiValueFilter(field_name="kind", child=forms.ChoiceField(choices=_types))

    class Meta:
        model = ImportJobItem
        fields = []
