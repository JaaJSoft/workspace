"""The notes module's user settings."""

from django.utils.translation import gettext
from rest_framework import serializers

from workspace.core.sidebar_settings import SidebarSettings
from workspace.users.services.settings import get_setting
from workspace.users.settings_registry import Preferences

from .services.folders import own_folder

FOLDER_PREFERENCES = ("defaultFolderUuid", "journalFolderUuid")


class NotesPreferences(Preferences):
    showTags = serializers.BooleanField()
    compactList = serializers.BooleanField()
    showFolders = serializers.BooleanField()
    showJournal = serializers.BooleanField()
    journalCalendar = serializers.BooleanField()
    showGroupFolders = serializers.BooleanField()
    defaultView = serializers.ChoiceField(choices=("all", "recent", "journal"))
    sortBy = serializers.ChoiceField(choices=("modified", "created", "name"))
    confirmBeforeDelete = serializers.BooleanField()
    hiddenItems = serializers.ListField(child=serializers.UUIDField(), max_length=2000)
    showHidden = serializers.BooleanField()
    defaultFolderUuid = serializers.UUIDField()
    journalFolderUuid = serializers.UUIDField()

    def validate(self, attrs):
        """Refuse a newly picked folder that is not one of the user's own.

        One already stored passes even once it is in the trash: the page sends
        every preference back on each change, and the next visit replaces it.
        """
        user = self.context["user"]
        stored = get_setting(user, "notes", "preferences", default={}) or {}
        refused = {
            key: [gettext("Choose one of your personal folders.")]
            for key in FOLDER_PREFERENCES
            if key in attrs
            and str(attrs[key]) != stored.get(key)
            and own_folder(user, attrs[key]) is None
        }
        if refused:
            raise serializers.ValidationError(refused)
        return attrs


class NotesSettings(SidebarSettings):
    preferences = NotesPreferences()
