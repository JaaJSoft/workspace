"""What Mail offers on a contact of the address book."""

from urllib.parse import quote

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from workspace.people.actions import PersonActionRegistry
from workspace.people.actions.base import EntryAction

from .queries import user_accounts


@PersonActionRegistry.register
class WriteEmailAction(EntryAction):
    id = "write_email"
    label = _("Write an email")
    short_label = pgettext_lazy("contact action", "Email")
    icon = "mail"
    kind = "emails"
    order = 10

    def resolve_state(self, user):
        # The composer sends from an active account only.
        return {"has_mail_account": user_accounts(user).filter(is_active=True).exists()}

    def is_available(self, user, obj, *, has_mail_account, **state):
        return has_mail_account and super().is_available(user, obj)

    def entry_url(self, entry):
        address = entry["value"].strip()
        return f"/mail?compose={quote(address)}" if address else ""
