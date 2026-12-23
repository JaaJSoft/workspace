"""The actions a contact offers.

``people`` owns the registry. An action that opens another module (writing an
email, inviting to an event) is registered by that module from its own
``AppConfig.ready()``, so the dependency points at ``people`` and never back.
"""

from workspace.common.actions import BaseActionRegistry


class PersonActionRegistry(BaseActionRegistry):
    """The action set a person can offer. ``PeopleConfig.ready()`` imports
    the action modules so registration happens at boot."""

    @classmethod
    def register(cls, action_cls):
        # Other modules register theirs after people did: the menu needs each
        # category in one run whatever the order the apps load in.
        super().register(action_cls)
        categories = list(type(action_cls.category))
        cls._actions.sort(key=lambda a: (categories.index(a.category), a.order))
        return action_cls

    @classmethod
    def state_for(cls, user):
        """What the actions need to know about *user*, resolved once."""
        state = {}
        for action in cls._actions:
            state.update(action.resolve_state(user))
        return state


def actions_for(user, persons):
    """``{uuid: [action]}`` for persons already known to be reachable, with
    their ``linked_user`` loaded when there are several."""
    state = PersonActionRegistry.state_for(user)
    return {
        str(person.uuid): PersonActionRegistry.get_available_actions(
            user, person, **state
        )
        for person in persons
    }
