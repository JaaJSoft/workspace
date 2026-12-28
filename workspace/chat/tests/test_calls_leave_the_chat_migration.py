"""The migrations that take the calls out of the chat: a call that was under
way does not read "Call started" for good, and nobody loses their choice about
the sounds.
"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [
    ("chat", "0033_message_search_splits_punctuation"),
    ("users", "0001_initial"),
]
AFTER = [("chat", "0035_delete_calls"), ("users", "0001_initial")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor.loader.build_graph()
    return executor.loader.project_state(targets).apps


def _latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


class CallsLeaveTheChatMigrationTests(TransactionTestCase):
    def setUp(self):
        self.old = _migrate(BEFORE)
        self.alice = self.old.get_model("auth", "User").objects.create(username="alice")

    def tearDown(self):
        _migrate(_latest())

    def call_line(self, state, **facts):
        """The line of a call of a conversation of its own."""
        conversation = self.old.get_model("chat", "Conversation").objects.create(
            created_by=self.alice
        )
        line = self.old.get_model("chat", "Message").objects.create(
            conversation=conversation,
            author=self.alice,
            kind="system",
            body=f"Call {state}",
            tool_data={"type": "call", "state": state, **facts},
        )
        self.old.get_model("chat", "CallSession").objects.create(
            conversation=conversation,
            started_by=self.alice,
            state=state,
            system_message=line,
        )
        return line.pk

    def test_a_call_under_way_is_over_and_the_others_read_as_before(self):
        under_way = self.call_line("active")
        over = self.call_line("ended", duration_seconds=300)

        Message = _migrate(AFTER).get_model("chat", "Message")

        line = Message.objects.get(pk=under_way)
        self.assertEqual(line.tool_data, {"type": "call", "state": "ended"})
        self.assertEqual(line.body, "Call ended")
        self.assertEqual(
            Message.objects.get(pk=over).tool_data,
            {"type": "call", "state": "ended", "duration_seconds": 300},
        )

    def test_the_choice_about_sounds_follows_both_ways(self):
        def choices(apps):
            return set(
                apps.get_model("users", "UserSetting").objects.values_list(
                    "module", "key", "value"
                )
            )

        self.old.get_model("users", "UserSetting").objects.create(
            user=self.alice, module="chat", key="call_sounds", value=False
        )

        self.assertEqual(choices(_migrate(AFTER)), {("calls", "sounds", False)})
        self.assertEqual(choices(_migrate(BEFORE)), {("chat", "call_sounds", False)})
