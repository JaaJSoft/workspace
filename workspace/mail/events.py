"""The events the mail module announces."""

from rest_framework import serializers

from workspace.core.events import Event


class _AboutADraft(Event):
    """How the newest save of a draft ended, once the mail server had its say.

    A save is answered before that. A reader gets the rest from the draft
    itself: it may have been saved again since.
    """

    uuid = serializers.UUIDField(source="pk")
    account = serializers.UUIDField(source="account_id")

    @staticmethod
    def recipients(draft, context):
        return [draft.account.owner_id]


class DraftSaved(_AboutADraft):
    """The newest version is in the Drafts folder, however many attempts it
    took."""

    type = "mail.draft.saved"


class DraftSaveFailed(_AboutADraft):
    """The newest version is not in the Drafts folder. Announced once per
    reason, not at each attempt."""

    type = "mail.draft.save_failed"
