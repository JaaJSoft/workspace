"""The filters of the vault's lists.

They narrow on what the server reads in the clear: the vault, the folder, the
tags, the favourite, the type, the dates. Names are ciphertext, so there is no
text search: a client finds an entry after opening the rows it listed.

Each list starts from the rows of the vaults the caller can open, so a vault
out of reach filters to nothing, like one that does not exist.
"""

from django import forms
from django_filters import rest_framework as filters

from workspace.common.filters import BooleanFilter, MultiValueFilter, OrderingFilter

from .models import EntryType, VaultEntry, VaultFolder, VaultTag

_DATES = {"created_at": "created_at", "updated_at": "updated_at"}


class FolderFilter(filters.FilterSet):
    vault = MultiValueFilter(child=forms.UUIDField())
    parent = MultiValueFilter(child=forms.UUIDField(), allow_none=True)

    class Meta:
        model = VaultFolder
        fields = []


class TagFilter(filters.FilterSet):
    vault = MultiValueFilter(child=forms.UUIDField())

    class Meta:
        model = VaultTag
        fields = []


class EntryFilter(filters.FilterSet):
    vault = MultiValueFilter(child=forms.UUIDField())
    folder = MultiValueFilter(child=forms.UUIDField(), allow_none=True)
    tag = MultiValueFilter(
        field_name="tags", child=forms.UUIDField(), allow_none=True, distinct=True
    )
    favorite = BooleanFilter(field_name="is_favorite")
    type = MultiValueFilter(child=forms.ChoiceField(choices=EntryType.choices))
    ordering = OrderingFilter(fields=_DATES)

    class Meta:
        model = VaultEntry
        fields = []


class TrashFilter(EntryFilter):
    deleted_at = filters.DateFromToRangeFilter()
    ordering = OrderingFilter(fields={**_DATES, "deleted_at": "deleted_at"})
