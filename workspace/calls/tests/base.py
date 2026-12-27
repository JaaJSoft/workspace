"""A conversation whose people call each other."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from workspace.calls.services import presence
from workspace.calls.services.calls import call_of
from workspace.calls.services.participants import enter
from workspace.calls.sse_provider import SLUG
from workspace.chat.models import Conversation, ConversationMember
from workspace.core.sse_registry import read_user_events
from workspace.users.serializers import UserSummarySerializer

User = get_user_model()


def summary(user):
    return dict(UserSummarySerializer(user).data)


def told(user, after=None):
    """What the calls told *user* past *after*, each event as ``(type, data)``."""
    entries, _position = read_user_events(SLUG, user.pk, after)
    return [(event["type"], event["data"]) for _position, event in entries]


def types(events):
    return [event_type for event_type, _data in events]


def new_conversation(*members, title=""):
    conversation = Conversation.objects.create(
        kind=Conversation.Kind.GROUP, title=title, created_by=members[0]
    )
    ConversationMember.objects.bulk_create(
        ConversationMember(conversation=conversation, user=user) for user in members
    )
    return conversation


class CallTestCase(TestCase):
    """Alice and Bob may be in the call, Carol may not."""

    @classmethod
    def setUpTestData(cls):
        cls.alice, cls.bob, cls.carol = (
            User.objects.create_user(username=name, password="x")
            for name in ("alice", "bob", "carol")
        )
        cls.conversation = new_conversation(cls.alice, cls.bob, title="Launch")
        cls.call, _ = call_of(cls.alice, "conversation", cls.conversation.pk)

    def committed(self, action, *args, **kwargs):
        """*action* as a request runs it: what it announces goes out."""
        with self.captureOnCommitCallbacks(execute=True):
            return action(*args, **kwargs)

    def enter(self, user, call=None):
        return self.committed(enter, call or self.call, user)

    def fall_silent(self, *participants):
        """Their pages stopped answering: a closed laptop, a lost network."""
        cache.delete_many(presence._key(one.pk) for one in participants)

    def put_out(self, user):
        """*user* is no longer in the conversation."""
        self.conversation.members.filter(user=user).delete()

    def api(self, user):
        client = APIClient()
        client.force_login(user)
        return client
