"""What vouched for an event stream when it opened, asked again while it runs."""

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import RequestFactory, TestCase

from workspace.core.services.stream_access import access_stands

User = get_user_model()


class AccessStandsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="first-pass")
        self.client.force_login(self.user)
        self.request = RequestFactory().get("/api/v1/stream")
        self.request.user = self.user
        # The session of the request that opened the stream, as it stood then.
        self.request.session = self.client.session

    def test_a_session_and_an_account_left_alone_still_stand(self):
        self.assertTrue(access_stands(self.request))

    def test_a_sign_out_ends_it(self):
        self.client.logout()

        self.assertFalse(access_stands(self.request))

    def test_a_disabled_account_ends_it(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertFalse(access_stands(self.request))

    def test_a_deleted_account_ends_it(self):
        User.objects.filter(pk=self.user.pk).delete()

        self.assertFalse(access_stands(self.request))

    def test_a_password_changed_from_another_device_ends_it(self):
        elsewhere = User.objects.get(pk=self.user.pk)
        elsewhere.set_password("second-pass")
        elsewhere.save()

        self.assertFalse(access_stands(self.request))

    def test_a_session_that_became_someone_elses_ends_it(self):
        other = User.objects.create_user(username="other", password="p")
        store = self.client.session
        store["_auth_user_id"] = str(other.pk)
        store.save()

        self.assertFalse(access_stands(self.request))

    def test_the_look_changes_nothing(self):
        """A request refuses a session that no longer holds and drops it, with
        a response to say so. A stream has none: it only reads."""
        key = self.request.session.session_key
        elsewhere = User.objects.get(pk=self.user.pk)
        elsewhere.set_password("second-pass")
        elsewhere.save()

        # The account, then the session.
        with self.assertNumQueries(2):
            access_stands(self.request)

        self.assertTrue(Session.objects.filter(session_key=key).exists())
        self.assertEqual(self.request.session.session_key, key)

    def test_a_request_no_session_vouched_for_stands_on_its_account(self):
        del self.request.session

        self.assertTrue(access_stands(self.request))

        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertFalse(access_stands(self.request))
