from uuid import uuid4

from django.utils.html import escapejs

from workspace.calls.models import Call
from workspace.calls.serializers import MESSAGE_MAX_LENGTH
from workspace.users.services.settings import set_setting

from .base import CallTestCase, new_conversation


def page_of(source_uuid, source_type="conversation"):
    return f"/calls/{source_type}/{source_uuid}"


def component(call, sounds="true"):
    return f"callPage('{escapejs(call.pk)}', {sounds})"


class CallPageTests(CallTestCase):
    def test_whoever_may_be_in_a_call_gets_its_page(self):
        self.client.force_login(self.bob)

        page = self.client.get(page_of(self.conversation.pk))

        self.assertContains(page, component(self.call))
        self.assertContains(page, "Launch")
        self.assertContains(page, f'href="/chat/{self.conversation.pk}"')
        self.assertContains(page, f'maxlength="{MESSAGE_MAX_LENGTH}"')

    def test_the_first_visit_makes_the_call(self):
        conversation = new_conversation(self.alice, self.bob)
        self.client.force_login(self.alice)

        for _visit in range(2):
            page = self.client.get(page_of(conversation.pk))

            call = Call.objects.get(source_uuid=conversation.pk)
            self.assertContains(page, component(call))

    def test_a_call_out_of_reach_reads_like_one_that_is_not_there(self):
        self.client.force_login(self.carol)

        answers = {
            (answer.status_code, answer.content)
            for answer in map(
                self.client.get,
                (
                    page_of(self.conversation.pk),
                    page_of(uuid4()),
                    page_of(self.conversation.pk, "event"),
                ),
            )
        }

        self.assertEqual({status for status, _body in answers}, {404})
        self.assertEqual(len(answers), 1)

    def test_a_visitor_logs_in_first(self):
        url = page_of(self.conversation.pk)

        self.assertRedirects(
            self.client.get(url), f"/login?next={url}", fetch_redirect_response=False
        )

    def test_the_page_plays_no_sound_to_whoever_turned_them_off(self):
        set_setting(self.alice, "calls", "sounds", False)
        self.client.force_login(self.alice)

        page = self.client.get(page_of(self.conversation.pk))

        self.assertContains(page, component(self.call, sounds="false"))


class CallPreferencesTests(CallTestCase):
    """What the chat's preferences hold about calls."""

    def test_the_sounds_are_on_until_they_are_turned_off(self):
        self.client.force_login(self.alice)

        self.assertContains(self.client.get("/chat"), "{ sounds: true }")

        set_setting(self.alice, "calls", "sounds", False)
        self.assertContains(self.client.get("/chat"), "{ sounds: false }")
