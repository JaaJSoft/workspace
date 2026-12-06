"""The people module's user settings."""

from rest_framework import serializers

from workspace.core.sidebar_settings import SidebarSettings

from .services.preferences import SORTS


class PeopleSettings(SidebarSettings):
    sort = serializers.ChoiceField(choices=SORTS)
