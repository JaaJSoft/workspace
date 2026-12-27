import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import AITask, BotProfile, UserMemory
from workspace.mail.models import MailAccount, MailFolder, MailMessage

from .agents import reply, scripted

User = get_user_model()


class BotListTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="test-assistant",
            first_name="AI",
            last_name="Assistant",
        )
        self.bot = BotProfile.objects.create(
            user=self.bot_user,
            system_prompt="You are helpful.",
            description="General assistant",
            is_public=True,
        )

    def test_unauthenticated_rejected(self):
        resp = self.client.get("/api/v1/ai/bots")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_list_bots(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        usernames = [b["username"] for b in resp.data]
        self.assertIn("test-assistant", usernames)

    def test_a_bot_is_its_account_as_every_user_is_shown_and_its_profile(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        [bot] = [b for b in resp.json() if b["username"] == "test-assistant"]
        self.assertEqual(
            bot,
            {
                "id": self.bot_user.pk,
                "username": "test-assistant",
                "first_name": "AI",
                "last_name": "Assistant",
                "avatar_url": f"/api/v1/users/{self.bot_user.pk}/avatar",
                "description": "General assistant",
                "created_at": bot["created_at"],
            },
        )
        self.assertTrue(bot["created_at"].endswith("Z"))
        self.assertNotIn("X-Has-More", resp)

    def test_a_bot_reached_two_ways_is_listed_once(self):
        from django.contrib.auth.models import Group

        group = Group.objects.create(name="testers")
        group.user_set.add(self.user)
        self.bot.allowed_users.add(self.user)
        self.bot.allowed_groups.add(group)
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        self.assertEqual(
            [b["username"] for b in resp.json()].count("test-assistant"), 1
        )

    def test_private_bot_hidden_from_list(self):
        self.bot.is_public = False
        self.bot.save()
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertNotIn("test-assistant", usernames)

    def test_private_bot_visible_to_allowed_user(self):
        self.bot.is_public = False
        self.bot.save()
        self.bot.allowed_users.add(self.user)
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertIn("test-assistant", usernames)

    def test_inactive_bot_user_hidden(self):
        self.bot_user.is_active = False
        self.bot_user.save()
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertNotIn("test-assistant", usernames)

    def test_inactive_bot_user_hidden_even_for_superuser(self):
        admin = User.objects.create_superuser(username="admin", password="pass123")
        self.bot_user.is_active = False
        self.bot_user.save()
        self.client.force_authenticate(admin)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertNotIn("test-assistant", usernames)

    def test_inactive_bot_user_hidden_even_if_allowed(self):
        self.bot.is_public = False
        self.bot.save()
        self.bot.allowed_users.add(self.user)
        self.bot_user.is_active = False
        self.bot_user.save()
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertNotIn("test-assistant", usernames)

    def test_private_bot_visible_to_creator(self):
        self.bot.is_public = False
        self.bot.created_by = self.user
        self.bot.save()
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertIn("test-assistant", usernames)

    def test_private_bot_visible_to_allowed_group(self):
        from django.contrib.auth.models import Group

        group = Group.objects.create(name="testers")
        group.user_set.add(self.user)
        self.bot.is_public = False
        self.bot.save()
        self.bot.allowed_groups.add(group)
        self.client.force_authenticate(self.user)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertIn("test-assistant", usernames)

    def test_superuser_sees_all_active_bots(self):
        admin = User.objects.create_superuser(username="admin", password="pass123")
        self.bot.is_public = False
        self.bot.save()
        self.client.force_authenticate(admin)
        resp = self.client.get("/api/v1/ai/bots")
        usernames = [b["username"] for b in resp.data]
        self.assertIn("test-assistant", usernames)


TASKS = "/api/v1/ai/tasks"


class MailFixtureMixin:
    """A user with a mail account, its inbox and one message; another user
    with the same."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="user", password="pass123")
        self.other = User.objects.create_user(username="other", password="pass123")
        self.account, self.folder, self.msg = self._mailbox(self.user)
        self.their_account, self.their_folder, self.their_msg = self._mailbox(
            self.other
        )
        self.client.force_authenticate(self.user)

    def _mailbox(self, owner):
        account = MailAccount.objects.create(
            owner=owner,
            email=f"{owner.username}@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username=f"{owner.username}@test.com",
        )
        folder = MailFolder.objects.create(
            account=account, name="INBOX", display_name="Inbox", folder_type="inbox"
        )
        message = MailMessage.objects.create(
            account=account, folder=folder, imap_uid=1, subject="Test"
        )
        return account, folder, message


@override_settings(AI_API_KEY="test-key", CELERY_TASK_ALWAYS_EAGER=False)
class TaskCreationTests(MailFixtureMixin, APITestCase):
    def setUp(self):
        super().setUp()
        for worker in (
            "workspace.ai.tasks.mail.summarize.delay",
            "workspace.ai.tasks.mail.compose_email.delay",
            "workspace.ai.tasks.mail.classify_mail_messages.delay",
            "workspace.ai.tasks.editor.editor_action.delay",
        ):
            patcher = patch(worker)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(cache.clear)

    def _start(self, **body):
        return self.client.post(TASKS, body, format="json")

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self._start(type="summarize", message=str(self.msg.uuid))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(AI_API_KEY="")
    def test_a_server_without_ai_answers_503_whatever_the_body(self):
        for body in ({}, {"type": "summarize", "message": str(self.msg.uuid)}):
            with self.subTest(body=body):
                resp = self.client.post(TASKS, body, format="json")
                self.assertEqual(resp.status_code, 503)
                self.assertEqual(list(resp.json()), ["detail"])
        self.assertFalse(AITask.objects.exists())

    def test_starting_a_task_answers_202_with_the_task(self):
        resp = self._start(type="summarize", message=str(self.msg.uuid))
        self.assertEqual(resp.status_code, 202, resp.content)
        data = resp.json()
        task = AITask.objects.get()
        self.assertEqual(
            data,
            {
                "uuid": str(task.uuid),
                "type": "summarize",
                "status": "pending",
                "progress": None,
                "error": "",
                "result": "",
                "result_html": None,
                "content_url": None,
                "model_used": "",
                "prompt_tokens": None,
                "completion_tokens": None,
                "generation_seconds": None,
                "answer_tokens": None,
                "answer_seconds": None,
                "created_at": data["created_at"],
                "completed_at": None,
            },
        )
        self.assertTrue(data["created_at"].endswith("Z"))
        self.assertEqual(task.owner, self.user)
        self.assertEqual(task.input_data, {"message_id": str(self.msg.uuid)})
        self.assertEqual(self.client.get(f"{TASKS}/{task.uuid}").json(), data)

    def test_each_type_hands_its_worker_what_it_works_from(self):
        cases = (
            (
                {
                    "type": "reply",
                    "message": str(self.msg.uuid),
                    "instructions": "Say yes",
                },
                {"message_id": str(self.msg.uuid), "instructions": "Say yes"},
            ),
            (
                {
                    "type": "compose",
                    "instructions": "Invite them",
                    "context": "Dear all",
                    "account": str(self.account.uuid),
                },
                {
                    "instructions": "Invite them",
                    "context": "Dear all",
                    "account_id": str(self.account.uuid),
                },
            ),
            (
                {"type": "compose", "instructions": "Invite them"},
                {"instructions": "Invite them", "context": ""},
            ),
            (
                {
                    "type": "editor",
                    "action": "custom",
                    "content": "x = 1",
                    "language": "python",
                    "instructions": "Rename x",
                },
                {
                    "action": "custom",
                    "content": "x = 1",
                    "language": "python",
                    "filename": "",
                    "instructions": "Rename x",
                },
            ),
        )
        for body, expected in cases:
            with self.subTest(body=body):
                resp = self.client.post(TASKS, body, format="json")
                self.assertEqual(resp.status_code, 202, resp.content)
                self.assertEqual(resp.json()["type"], body["type"])
                task = AITask.objects.get(pk=resp.json()["uuid"])
                self.assertEqual(task.input_data, expected)

    def test_a_type_that_is_missing_unknown_or_not_started_by_hand_is_refused(self):
        for body in ({}, {"type": "translate"}, {"type": "chat"}, {"type": "agent"}):
            with self.subTest(body=body):
                resp = self.client.post(TASKS, body, format="json")
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["type"])
        self.assertFalse(AITask.objects.exists())

    def test_the_fields_of_a_type_are_checked(self):
        for body, refused in (
            ({"type": "summarize"}, ["message"]),
            ({"type": "reply", "message": str(self.msg.uuid)}, ["instructions"]),
            ({"type": "compose"}, ["instructions"]),
            ({"type": "editor", "action": "custom", "content": "x"}, ["instructions"]),
            ({"type": "editor", "action": "shout", "content": "x"}, ["action"]),
            ({"type": "classify", "folder": "nope"}, ["folder"]),
        ):
            with self.subTest(body=body):
                resp = self.client.post(TASKS, body, format="json")
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), refused)
        self.assertFalse(AITask.objects.exists())

    def test_a_row_of_someone_else_is_refused_like_one_that_does_not_exist(self):
        # A refusal quotes the id it was sent, the one part that may differ.
        def refusal(field, value, **body):
            resp = self.client.post(TASKS, {**body, field: str(value)}, format="json")
            return resp.status_code, resp.content.replace(str(value).encode(), b"<id>")

        cases = (
            ("message", self.their_msg.uuid, {"type": "summarize"}),
            ("message", self.their_msg.uuid, {"type": "reply", "instructions": "x"}),
            (
                "account",
                self.their_account.uuid,
                {"type": "compose", "instructions": "x"},
            ),
            ("account", self.their_account.uuid, {"type": "classify"}),
            ("folder", self.their_folder.uuid, {"type": "classify"}),
        )
        for field, hidden, body in cases:
            with self.subTest(field=field, type=body["type"]):
                absent = refusal(field, uuid.uuid4(), **body)
                self.assertEqual(absent[0], 400)
                self.assertEqual(refusal(field, hidden, **body), absent)
        self.assertFalse(AITask.objects.exists())

    def test_a_message_retired_since_it_was_opened_is_still_worked_on(self):
        # A move retires the row when the server does not say where the copy
        # went, and a sync retires one it no longer finds: the message the
        # caller opened is still theirs, and the worker reads it.
        from django.utils import timezone

        MailMessage.objects.filter(pk=self.msg.pk).update(deleted_at=timezone.now())
        for body in (
            {"type": "summarize"},
            {"type": "reply", "instructions": "Say yes"},
        ):
            with self.subTest(type=body["type"]):
                resp = self._start(message=str(self.msg.uuid), **body)
                self.assertEqual(resp.status_code, 202, resp.content)

    def test_a_folder_of_another_account_than_the_one_named_is_refused(self):
        second, their_inbox, _message = self._mailbox(
            User.objects.create_user(username="third", password="pass123")
        )
        second.owner = self.user
        second.save(update_fields=["owner"])
        resp = self._start(
            type="classify",
            account=str(self.account.uuid),
            folder=str(their_inbox.uuid),
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["folder"])

    def test_a_use_of_ai_the_caller_switched_off_is_a_403(self):
        from workspace.users.services.settings import set_setting

        set_setting(self.user, "mail", "ai_manual", False)
        resp = self._start(type="summarize", message=str(self.msg.uuid))
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(list(resp.json()), ["detail"])
        # The editor is no mail feature: the switch does not reach it.
        resp = self._start(type="editor", action="improve", content="x")
        self.assertEqual(resp.status_code, 202)


class TaskReadTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.other = User.objects.create_user(username="other", password="pass123")
        self.task = self._task(
            status=AITask.Status.COMPLETED, result="**Summary** of the email."
        )
        self.client.force_authenticate(self.user)

    def _task(self, owner=None, **fields):
        fields.setdefault("task_type", AITask.TaskType.SUMMARIZE)
        return AITask.objects.create(owner=owner or self.user, **fields)

    def _uuids(self, **params):
        resp = self.client.get(TASKS, params)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row["uuid"] for row in resp.json()]

    def test_a_completed_task_reads_complete(self):
        data = self.client.get(f"{TASKS}/{self.task.uuid}").json()
        self.assertEqual(data["status"], "completed")
        self.assertEqual(data["progress"], 1.0)
        self.assertEqual(data["result"], "**Summary** of the email.")
        self.assertIn("<strong>Summary</strong>", data["result_html"])

    def test_a_task_at_work_reads_running_with_no_progress(self):
        task = self._task(status=AITask.Status.RUNNING)
        data = self.client.get(f"{TASKS}/{task.uuid}").json()
        self.assertEqual(data["status"], "running")
        self.assertIsNone(data["progress"])

    def test_a_task_of_someone_else_answers_like_one_that_does_not_exist(self):
        theirs = self._task(self.other)
        hidden = self.client.get(f"{TASKS}/{theirs.uuid}")
        absent = self.client.get(f"{TASKS}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_the_list_is_ones_own_tasks_newest_first_and_paged(self):
        newer = self._task(task_type=AITask.TaskType.EDITOR)
        self._task(self.other)
        resp = self.client.get(TASKS, {"limit": 1, "count": "true"})
        self.assertEqual([row["uuid"] for row in resp.json()], [str(newer.uuid)])
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual(resp["X-Total-Count"], "2")
        self.assertEqual(self._uuids(), [str(newer.uuid), str(self.task.uuid)])

    def test_filters(self):
        editor = self._task(task_type=AITask.TaskType.EDITOR)
        failed = self._task(status=AITask.Status.FAILED)
        for params, expected in (
            ({"type": "editor"}, [editor]),
            ({"type": "editor,summarize"}, [failed, editor, self.task]),
            ({"status": "failed"}, [failed]),
            ({"status": "completed,failed"}, [failed, self.task]),
            ({"type": "summarize", "status": "pending"}, []),
            ({"ordering": "created_at"}, [self.task, editor, failed]),
        ):
            with self.subTest(params=params):
                self.assertEqual(self._uuids(**params), [str(t.uuid) for t in expected])

    def test_a_malformed_filter_is_a_400_naming_it(self):
        for name, value in (("type", "nope"), ("status", "processing")):
            with self.subTest(name=name):
                resp = self.client.get(TASKS, {name: value})
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), [name])


class MemoryAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", password="pass123")
        BotProfile.objects.create(user=self.bot_user)
        self.client.force_authenticate(self.user)

    def test_list_memories(self):
        UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )
        UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="lang", content="Python"
        )
        resp = self.client.get("/api/v1/ai/memories")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 2)

    def test_a_memory_is_addressed_by_its_uuid(self):
        mem = UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )
        [listed] = self.client.get("/api/v1/ai/memories").json()
        self.assertEqual(listed["uuid"], str(mem.uuid))
        self.assertNotIn("id", listed)
        resp = self.client.patch(
            f"/api/v1/ai/memories/{listed['uuid']}",
            data={"content": "Pierre C."},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)

    def test_list_memories_only_own(self):
        other = User.objects.create_user(username="other", password="pass123")
        UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )
        UserMemory.objects.create(
            user=other, bot=self.bot_user, key="name", content="Jean"
        )
        resp = self.client.get("/api/v1/ai/memories")
        self.assertEqual(len(resp.json()), 1)

    def test_delete_memory(self):
        mem = UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )
        resp = self.client.delete(f"/api/v1/ai/memories/{mem.uuid}")
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(UserMemory.objects.filter(pk=mem.uuid).exists())

    def test_delete_other_user_memory_404(self):
        other = User.objects.create_user(username="other", password="pass123")
        mem = UserMemory.objects.create(
            user=other, bot=self.bot_user, key="name", content="Jean"
        )
        resp = self.client.delete(f"/api/v1/ai/memories/{mem.uuid}")
        self.assertEqual(resp.status_code, 404)

    def test_patch_memory(self):
        mem = UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )
        resp = self.client.patch(
            f"/api/v1/ai/memories/{mem.uuid}",
            data={"content": "Paul"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        mem.refresh_from_db()
        self.assertEqual(mem.content, "Paul")

    def _memory(self, key, bot=None):
        return UserMemory.objects.create(
            user=self.user, bot=bot or self.bot_user, key=key, content="x"
        )

    def _rename(self, memory, key):
        return self.client.patch(
            f"/api/v1/ai/memories/{memory.uuid}", data={"key": key}, format="json"
        )

    def test_renaming_a_memory_onto_a_taken_key_is_refused(self):
        self._memory("name")
        memory = self._memory("lang")

        resp = self._rename(memory, "name")

        self.assertEqual(resp.status_code, 400)
        self.assertIn("key", resp.json())
        memory.refresh_from_db()
        self.assertEqual(memory.key, "lang")

    def test_a_memory_may_be_saved_under_its_own_key(self):
        memory = self._memory("lang")
        self.assertEqual(self._rename(memory, "lang").status_code, 200)

    def test_a_key_another_bot_holds_is_free(self):
        other_bot = User.objects.create_user(username="bot2", password="pass123")
        BotProfile.objects.create(user=other_bot)
        self._memory("name", bot=other_bot)
        memory = self._memory("lang")

        self.assertEqual(self._rename(memory, "name").status_code, 200)

    def _written_meanwhile(self, write):
        from workspace.ai.serializers import UserMemorySerializer

        real_is_valid = UserMemorySerializer.is_valid

        def is_valid(serializer, *args, **kwargs):
            valid = real_is_valid(serializer, *args, **kwargs)
            write()
            return valid

        return patch.object(UserMemorySerializer, "is_valid", is_valid)

    def test_a_key_the_assistant_takes_while_renaming_is_refused(self):
        """The assistant saves a memory under that key after the check: the
        rename is refused like a key already taken, not a 500."""
        memory = self._memory("lang")
        with self._written_meanwhile(lambda: self._memory("name")):
            resp = self._rename(memory, "name")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("key", resp.json())
        memory.refresh_from_db()
        self.assertEqual(memory.key, "lang")

    def test_a_memory_forgotten_while_correcting_answers_like_an_absent_one(self):
        memory = self._memory("lang")
        with self._written_meanwhile(
            lambda: UserMemory.objects.filter(pk=memory.pk).delete()
        ):
            forgotten = self._rename(memory, "language")
        absent = self._rename(memory, "language")
        self.assertEqual(forgotten.status_code, 404)
        self.assertEqual(forgotten.content, absent.content)
        self.assertFalse(UserMemory.objects.filter(pk=memory.pk).exists())


@override_settings(AI_API_KEY="test-key")
class ClassifyTaskTests(MailFixtureMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(cache.clear)

    def _classify(self, **body):
        return self.client.post(TASKS, {"type": "classify", **body}, format="json")

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_creates_task_for_unclassified(self, mock_delay):
        resp = self._classify()
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resp.json()["type"], "classify")
        task = AITask.objects.get(pk=resp.json()["uuid"])
        self.assertEqual(task.input_data["message_uuids"], [str(self.msg.uuid)])
        mock_delay.assert_called_once()

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_a_second_sorting_within_the_window_is_a_429(self, mock_delay):
        self.assertEqual(self._classify().status_code, status.HTTP_202_ACCEPTED)
        again = self._classify()
        self.assertEqual(again.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(list(again.json()), ["detail"])
        self.assertEqual(AITask.objects.count(), 1)
        # Someone else is not held back by it.
        self.client.force_authenticate(self.other)
        self.assertEqual(self._classify().status_code, status.HTTP_202_ACCEPTED)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_a_double_click_starts_one_sorting(self, mock_delay):
        """The first click's task lands while the second request gathers its
        messages, after its early check: it is refused all the same."""
        from workspace.mail import queries

        real_user_messages = queries.user_messages

        def first_click_lands(user):
            AITask.objects.create(owner=user, task_type=AITask.TaskType.CLASSIFY)
            return real_user_messages(user)

        with patch.object(queries, "user_messages", first_click_lands):
            resp = self._classify()
        self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(AITask.objects.count(), 1)
        mock_delay.assert_not_called()

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_the_sorting_is_enqueued_once_its_row_is_committed(self, mock_delay):
        from django.db import connection

        outside = len(connection.atomic_blocks)
        depths = []
        mock_delay.side_effect = lambda *args: depths.append(
            len(connection.atomic_blocks)
        )
        self.assertEqual(self._classify().status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(depths, [outside])

    def test_the_mail_sorting_switch_is_its_own(self):
        from workspace.users.services.settings import set_setting

        set_setting(self.user, "mail", "ai_classify", False)
        self.assertEqual(self._classify().status_code, 403)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_excludes_already_labeled_messages(self, mock_delay):
        from workspace.mail.models import MailMessageLabel

        label = self.account.owner.mail_labels.first()
        MailMessageLabel.objects.create(message=self.msg, label=label)

        resp = self._classify()
        self.assertEqual(resp.status_code, 202)
        ai_task = AITask.objects.get(pk=resp.data["uuid"])
        self.assertEqual(ai_task.input_data["message_uuids"], [])

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_only_the_account_named_is_sorted(self, mock_delay):
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="second@test.com",
        )
        inbox = MailFolder.objects.create(
            account=second, name="INBOX", display_name="Inbox", folder_type="inbox"
        )
        elsewhere = MailMessage.objects.create(
            account=second, folder=inbox, imap_uid=1, subject="Elsewhere"
        )
        resp = self._classify(account=str(second.uuid))
        self.assertEqual(resp.status_code, 202, resp.content)
        ai_task = AITask.objects.get(pk=resp.data["uuid"])
        self.assertEqual(ai_task.input_data["message_uuids"], [str(elsewhere.uuid)])

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False)
    @patch("workspace.ai.tasks.mail.classify_mail_messages.delay")
    def test_classify_folder_includes_alias_messages(self, mock_delay):
        canonical = MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
        )
        alias = MailFolder.objects.create(
            account=self.account,
            name="Corbeille",
            display_name="Corbeille",
            folder_type="trash",
            alias_of=canonical,
        )
        alias_msg = MailMessage.objects.create(
            account=self.account, folder=alias, imap_uid=99, subject="in alias"
        )
        resp = self._classify(folder=str(canonical.uuid))
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        ai_task = AITask.objects.get(pk=resp.data["uuid"])
        self.assertIn(str(alias_msg.uuid), ai_task.input_data["message_uuids"])

    def test_manual_classify_never_notifies_about_the_users_own_action(self):
        # CELERY_TASK_ALWAYS_EAGER defaults to True outside an override, so
        # dispatch() -> .delay() runs classify_mail_messages synchronously
        # here, exercising the real notify path instead of a mocked one.
        from workspace.notifications.models import Notification
        from workspace.users.services.settings import set_setting

        set_setting(self.user, "mail", "notify_mode", "labels")

        with (
            scripted(reply('{"results": [{"i": 1, "labels": ["Urgent"]}]}')),
            patch("workspace.notifications.tasks.send_push_notification.delay"),
        ):
            resp = self._classify()

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(self.msg.message_labels.get().label.name, "Urgent")
        self.assertEqual(Notification.objects.filter(recipient=self.user).count(), 0)


class MemoryListFilterTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="memuser", password="pass123")
        self.bot = self._bot("helper")
        self.other_bot = self._bot("Élodie")
        self.name = self._memory("name", "Pierre")
        self.lang = self._memory("lang", "Python")
        self.city = self._memory("city", "Lyon", bot=self.other_bot)
        self.client.force_authenticate(self.user)

    def _bot(self, username):
        bot = User.objects.create_user(username=username, password="pass123")
        BotProfile.objects.create(user=bot)
        return bot

    def _memory(self, key, content, bot=None):
        return UserMemory.objects.create(
            user=self.user, bot=bot or self.bot, key=key, content=content
        )

    def _keys(self, **params):
        resp = self.client.get("/api/v1/ai/memories", params)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row["key"] for row in resp.json()]

    def test_a_memory_shows_the_assistant_it_belongs_to(self):
        resp = self.client.get(f"/api/v1/ai/memories/{self.name.uuid}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(
            data,
            {
                "uuid": str(self.name.uuid),
                "key": "name",
                "content": "Pierre",
                "bot": {
                    "id": self.bot.pk,
                    "username": "helper",
                    "first_name": "",
                    "last_name": "",
                    "avatar_url": f"/api/v1/users/{self.bot.pk}/avatar",
                },
                "created_at": data["created_at"],
                "updated_at": data["updated_at"],
            },
        )

    def test_filters(self):
        for params, expected in (
            ({}, ["city", "lang", "name"]),
            ({"bot": self.bot.pk}, ["lang", "name"]),
            ({"bot": f"{self.bot.pk},{self.other_bot.pk}"}, ["city", "lang", "name"]),
            ({"bot_username": "elodie"}, ["city"]),
            ({"bot_username": "nobody"}, []),
            ({"q": "pyth"}, ["lang"]),
            ({"q": "NAM"}, ["name"]),
        ):
            with self.subTest(params=params):
                self.assertEqual(self._keys(**params), expected)

    def test_the_word_me_is_taken_like_on_every_filter_on_a_user(self):
        # Nobody is their own assistant: alone it matches nothing.
        self.assertEqual(self._keys(bot="me"), [])
        self.assertEqual(self._keys(bot=f"me,{self.other_bot.pk}"), ["city"])

    def test_the_list_is_paged(self):
        resp = self.client.get("/api/v1/ai/memories", {"limit": 2})
        self.assertEqual([row["key"] for row in resp.json()], ["city", "lang"])
        self.assertEqual(resp["X-Has-More"], "true")

    def test_a_non_numeric_bot_is_a_400_naming_it(self):
        resp = self.client.get("/api/v1/ai/memories", {"bot": "abc"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.json()), ["bot"])

    def test_a_patch_cannot_hand_a_memory_to_another_assistant(self):
        resp = self.client.patch(
            f"/api/v1/ai/memories/{self.name.uuid}",
            {"bot": self.other_bot.pk, "content": "Paul"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.name.refresh_from_db()
        self.assertEqual(self.name.bot, self.bot)
        self.assertEqual(self.name.content, "Paul")

    def test_a_memory_of_someone_else_answers_like_one_that_does_not_exist(self):
        other = User.objects.create_user(username="other", password="pass123")
        theirs = UserMemory.objects.create(
            user=other, bot=self.bot, key="name", content="Jean"
        )
        absent = uuid.uuid4()
        for method, kwargs in (
            ("get", {}),
            ("patch", {"data": {"content": "x"}, "format": "json"}),
            ("delete", {}),
        ):
            with self.subTest(method=method):
                send = getattr(self.client, method)
                hidden = send(f"/api/v1/ai/memories/{theirs.uuid}", **kwargs)
                missing = send(f"/api/v1/ai/memories/{absent}", **kwargs)
                self.assertEqual(hidden.status_code, 404)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (missing.status_code, missing.content),
                )
        theirs.refresh_from_db()
        self.assertEqual(theirs.content, "Jean")
