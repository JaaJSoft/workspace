"""What Calendar offers on a contact of the address book."""

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from workspace.people.actions import PersonActionRegistry
from workspace.people.actions.base import ContactAction, target

from .services.address_book import is_invitable


@PersonActionRegistry.register
class InviteToEventAction(ContactAction):
    id = "invite_to_event"
    label = _("Invite to an event")
    short_label = pgettext_lazy("contact action", "Invite")
    icon = "calendar-plus"
    order = 40

    def is_available(self, user, obj, **state):
        return is_invitable(user, obj)

    def targets(self, person):
        return [
            target(
                f"/calendar?action=new-event&person={person.uuid}", person.display_name
            )
        ]
