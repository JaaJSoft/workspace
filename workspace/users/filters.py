"""The filters of the module's lists."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django_filters import rest_framework as filters

from workspace.common.filters import MultiValueFilter, TextSearchFilter

from .models import UserSetting


class UserFilter(filters.FilterSet):
    q = TextSearchFilter(
        fields=("username", "first_name", "last_name"),
        help_text="Text in the username, the first name or the last name.",
    )

    class Meta:
        model = get_user_model()
        fields = []


class GroupFilter(filters.FilterSet):
    q = TextSearchFilter(fields=("name",))

    class Meta:
        model = Group
        fields = []


class SettingFilter(filters.FilterSet):
    module = MultiValueFilter()

    class Meta:
        model = UserSetting
        fields = []
