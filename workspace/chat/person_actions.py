"""What Chat offers on a contact of the address book."""

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from workspace.people.actions import PersonActionRegistry
from workspace.people.actions.base import ContactAction, target


@PersonActionRegistry.register
class SendMessageAction(ContactAction):
    id = "send_message"
    label = _("Send a message")
    short_label = pgettext_lazy("contact action", "Message")
    icon = "message-circle"
    order = 30

    def is_available(self, user, obj, **state):
        return obj.linked_user_id != user.pk and super().is_available(user, obj)

    def targets(self, person):
        account = person.linked_user
        if account is None or not account.is_active:
            return []
        return [target(f"/chat?dm={account.pk}", account.username)]
