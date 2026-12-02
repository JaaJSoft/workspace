"""The two available-actions endpoints: entries, and vaults.

Their one hard rule is that a list survives its worst member: an entry in
someone else's vault and a UUID that names nothing both come back as an
empty list under their own key, so the other answers stand and the client
reads every uuid it sent.
"""

import json
import uuid

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.common.serializers import ActionSerializer, UuidListSerializer
from workspace.vault.models import EntryField, EntryType, VaultEntry
from workspace.vault.tests.api import JSON
from workspace.vault.tests.factories import make_account, make_key_wrap, make_vault

ENTRIES_URL = "/api/v1/vault/entries/available-actions"
VAULTS_URL = "/api/v1/vault/vaults/available-actions"
UUID_CAP = UuidListSerializer().fields["uuids"].max_length
ACTION_KEYS = set(ActionSerializer().fields)


class EntryActionsTests(TestCase):
    def setUp(self):
        self.user, _, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.entry = self._entry(self.vault, "AQID")

        self.other_user, _, _ = make_account("stranger")
        self.other_vault = make_vault(self.other_user)
        self.other_entry = self._entry(self.other_vault, "AQIE")

    def _entry(self, vault, name):
        return VaultEntry.objects.create(
            vault=vault,
            type=EntryType.LOGIN,
            encrypted_name=name,
            metadata_sig="AQ",
        )

    def _post(self, uuids):
        return self.client.post(ENTRIES_URL, {"uuids": uuids}, JSON)

    def _ids(self, entry):
        response = self._post([str(entry.uuid)])
        self.assertEqual(response.status_code, 200, response.content)
        return [action["id"] for action in response.json()[str(entry.uuid)]]

    def test_an_own_entry_gets_its_actions(self):
        response = self._post([str(self.entry.uuid)])
        self.assertEqual(response.status_code, 200)
        actions = response.json()[str(self.entry.uuid)]
        ids = [action["id"] for action in actions]
        self.assertIn("edit", ids)
        self.assertIn("trash", ids)
        for action in actions:
            self.assertEqual(set(action), ACTION_KEYS)

    def test_an_entry_in_another_vault_gets_an_empty_list_not_an_error(self):
        """A 404 here would take the whole list down over a UUID the caller
        may simply have gone stale on."""
        response = self._post([str(self.other_entry.uuid)])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {str(self.other_entry.uuid): []})

    def test_a_uuid_that_names_nothing_answers_exactly_the_same(self):
        absent = str(uuid.uuid4())
        theirs = str(self.other_entry.uuid)
        response = self._post([absent, theirs])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {absent: [], theirs: []})

    def test_a_trashed_entry_out_of_reach_answers_like_a_live_one(self):
        theirs = str(self.other_entry.uuid)
        live = self._post([theirs])
        VaultEntry.objects.filter(pk=self.other_entry.pk).update(
            deleted_at=timezone.now()
        )
        trashed = self._post([theirs])
        self.assertEqual(
            (live.status_code, live.content), (trashed.status_code, trashed.content)
        )

    def test_every_submitted_uuid_gets_a_key(self):
        """A missing key would force every client to check for holes."""
        absent = str(uuid.uuid4())
        response = self._post([str(self.entry.uuid), absent])
        self.assertEqual(set(response.json()), {str(self.entry.uuid), absent})

    def test_a_uuid_comes_back_under_its_canonical_spelling(self):
        """UUIDs have several valid spellings and one canonical form: the
        answer is keyed by the form every other answer of the API uses."""
        canonical = str(self.entry.uuid)
        for submitted in (canonical.upper(), f"{{{canonical}}}", self.entry.uuid.hex):
            with self.subTest(submitted=submitted):
                response = self._post([submitted])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.json()), [canonical])
                self.assertTrue(response.json()[canonical])

    def test_two_spellings_of_one_uuid_are_one_uuid_listed_twice(self):
        lower = str(self.entry.uuid)
        response = self._post([lower, lower.upper()])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])

    def test_a_uuid_listed_twice_is_refused(self):
        response = self._post([str(self.entry.uuid)] * 3)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])

    def test_a_body_whose_top_level_is_not_an_object_answers_400(self):
        """A JSON array or scalar hands the view a list or an int, and
        reading a key off it would be a 500 where the schema says 400."""
        for body in ([str(self.entry.uuid)], 42, "nope"):
            with self.subTest(body=body):
                # Encoded here: the test client sends a string as it is,
                # which would be no JSON at all.
                response = self.client.post(ENTRIES_URL, json.dumps(body), JSON)
                self.assertEqual(response.status_code, 400)

    def test_a_row_of_an_unknown_type_does_not_take_the_list_down(self):
        """type is a Python-side choice, so a fixture or a migration can put
        a value in the column that no proxy claims. One such row must not
        cost the other entries of the list their answer."""
        VaultEntry.objects.filter(pk=self.entry.pk).update(type="ghost")
        healthy = self._entry(self.vault, "AQIF")
        response = self._post([str(self.entry.uuid), str(healthy.uuid)])
        self.assertEqual(response.status_code, 200)
        ids = [a["id"] for a in response.json()[str(self.entry.uuid)]]
        self.assertIn("edit", ids)
        self.assertNotIn("copy_password", ids)
        self.assertTrue(response.json()[str(healthy.uuid)])

    def test_a_trashed_entry_gets_the_trash_actions(self):
        self.entry.deleted_at = timezone.now()
        self.entry.save(update_fields=["deleted_at"])
        self.assertEqual(sorted(self._ids(self.entry)), ["delete_forever", "restore"])

    def test_a_member_is_not_offered_the_destruction_of_a_trashed_entry(self):
        make_key_wrap(self.other_vault, self.user)
        self.assertIn("edit", self._ids(self.other_entry))
        VaultEntry.objects.filter(pk=self.other_entry.pk).update(
            deleted_at=timezone.now()
        )
        self.assertEqual(self._ids(self.other_entry), ["restore"])

    def test_a_malformed_uuid_answers_400(self):
        response = self._post(["not-a-uuid"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])

    def test_an_empty_list_answers_400(self):
        response = self._post([])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])

    def test_a_body_that_is_not_a_list_answers_400(self):
        response = self.client.post(ENTRIES_URL, {"uuids": "nope"}, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])

    def test_a_list_above_the_cap_is_refused_not_truncated(self):
        self.assertEqual(UUID_CAP, 1000)
        response = self._post([str(uuid.uuid4()) for _ in range(UUID_CAP + 1)])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])

    def test_a_list_at_the_cap_is_answered_whole(self):
        asked = [str(self.entry.uuid)] + [
            str(uuid.uuid4()) for _ in range(UUID_CAP - 1)
        ]
        response = self._post(asked)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), UUID_CAP)
        self.assertTrue(response.json()[str(self.entry.uuid)])

    def test_a_target_in_the_body_is_not_read(self):
        """Vaults have an endpoint of their own: asking this one about a
        vault is asking about an entry that does not exist."""
        response = self.client.post(
            ENTRIES_URL, {"uuids": [str(self.vault.uuid)], "target": "vault"}, JSON
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {str(self.vault.uuid): []})

    def test_the_response_is_never_stored_by_a_cache(self):
        response = self._post([str(self.entry.uuid)])
        self.assertIn("no-store", response["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self._post([str(self.entry.uuid)])
        self.assertIn(response.status_code, (302, 401, 403))

    def test_the_list_does_not_grow_a_query_per_entry(self):
        """Two measurements rather than one pinned number: the absolute count
        moves with whatever Django has already cached in the process, so only
        its invariance under a growing list means anything."""

        def count(uuids):
            with CaptureQueriesContext(connection) as captured:
                response = self._post(uuids)
            # A request refused before it loads a row costs the same
            # whatever it names.
            self.assertEqual(response.status_code, 200)
            self.assertCountEqual(response.json(), uuids)
            return len(captured.captured_queries)

        few = [str(self._entry(self._member_vault(0), "AQ0").uuid)]
        count(few)  # warm whatever the first request caches
        baseline = count(few)
        many = few + [
            str(self._entry(self._member_vault(i), f"AR{i}").uuid) for i in range(1, 20)
        ]
        self.assertEqual(count(many), baseline)

    def _member_vault(self, index):
        """A vault the caller reaches through a wrap, not by owning it.

        An owned vault's role is decidable from the row already loaded, so
        only these make the query count guard the member path."""
        vault = make_vault(self.other_user, encrypted_name=f"AQ{index:02d}")
        make_key_wrap(vault, self.user)
        return vault

    def test_a_login_entry_without_a_key_is_not_offered_the_totp_action(self):
        """The type declares a totp field; this row does not carry one. The
        menu must not offer a copy of a code that does not exist."""
        EntryField.objects.create(
            entry=self.entry, field_id="password", encrypted_value="AQID"
        )
        ids = self._ids(self.entry)
        self.assertIn("copy_password", ids)
        self.assertNotIn("copy_totp", ids)

    def test_the_totp_action_appears_once_the_row_carries_a_key(self):
        EntryField.objects.create(
            entry=self.entry, field_id="totp", encrypted_value="AQID"
        )
        self.assertIn("copy_totp", self._ids(self.entry))

    def test_the_field_lookup_does_not_cost_a_query_per_entry(self):
        """The prefetch is the point: without it a list of a thousand entries
        would issue a thousand extra queries, which is the shape the
        registry's purity rule exists to keep out.

        Asserted as an invariant rather than as a number - a fixed count
        passes for the wrong reason the day an unrelated query is added or
        removed, while "growing the list does not grow the query count"
        fails only for the defect it names.
        """
        rows = [self._entry(self.vault, f"AQI{n}") for n in range(3)]
        for row in [self.entry, *rows]:
            EntryField.objects.create(
                entry=row, field_id="totp", encrypted_value="AQID"
            )

        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get("/api/v1/vault/vaults")
        few = [str(self.entry.uuid)]
        many = [str(row.uuid) for row in [self.entry, *rows]]
        with CaptureQueriesContext(connection) as small:
            one = self._post(few)
        with CaptureQueriesContext(connection) as large:
            several = self._post(many)

        # Both read the fields: a request refused before it does costs the
        # same whatever it names.
        for response, asked in ((one, few), (several, many)):
            self.assertEqual(response.status_code, 200)
            self.assertCountEqual(response.json(), asked)
            for actions in response.json().values():
                self.assertIn("copy_totp", [action["id"] for action in actions])
        self.assertEqual(len(large), len(small))


class VaultActionsTests(TestCase):
    """The same question, asked about vaults rather than entries."""

    def setUp(self):
        self.user, _, _ = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)

        self.other_user, _, _ = make_account("stranger")
        self.other_vault = make_vault(self.other_user)

        # A vault the user can open without owning: a key wrap makes them a
        # member, which is the role every vault action refuses.
        self.shared = make_vault(self.other_user)
        make_key_wrap(self.shared, self.user)

    def _post(self, uuids):
        return self.client.post(VAULTS_URL, {"uuids": uuids}, JSON)

    def test_the_owner_gets_the_vault_action_set(self):
        response = self._post([str(self.vault.uuid)])
        self.assertEqual(response.status_code, 200)
        actions = response.json()[str(self.vault.uuid)]
        self.assertEqual(
            [action["id"] for action in actions],
            ["rename", "set_appearance", "favorite", "unfavorite", "delete"],
        )
        for action in actions:
            self.assertEqual(set(action), ACTION_KEYS)

    def test_a_member_gets_a_key_and_an_empty_list(self):
        """Reachable and un-actionable are different answers from absent: the
        vault opens, and nothing about it may be rewritten."""
        response = self._post([str(self.shared.uuid)])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[str(self.shared.uuid)], [])

    def test_an_unreachable_vault_answers_like_one_that_does_not_exist(self):
        absent = str(uuid.uuid4())
        response = self._post([str(self.other_vault.uuid), absent])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {str(self.other_vault.uuid): [], absent: []})

    def test_every_submitted_uuid_gets_a_key_in_its_canonical_spelling(self):
        absent = str(uuid.uuid4())
        response = self._post(
            [str(self.vault.uuid).upper(), str(self.shared.uuid), absent]
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.json()),
            [str(self.vault.uuid), str(self.shared.uuid), absent],
        )
        self.assertTrue(response.json()[str(self.vault.uuid)])

    def test_an_entry_uuid_asked_for_as_a_vault_gets_an_empty_list(self):
        """The two namespaces do not overlap, and neither endpoint falls
        back on the other: an entry is not a vault."""
        entry = VaultEntry.objects.create(
            vault=self.vault,
            type=EntryType.LOGIN,
            encrypted_name="AQID",
            metadata_sig="AQ",
        )
        response = self._post([str(entry.uuid)])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {str(entry.uuid): []})

    def test_a_malformed_an_empty_or_a_repeated_list_answers_400(self):
        for uuids in (
            ["not-a-uuid"],
            [],
            "nope",
            [str(self.vault.uuid)] * 2,
            [str(uuid.uuid4()) for _ in range(UUID_CAP + 1)],
        ):
            with self.subTest(uuids=str(uuids)[:40]):
                response = self._post(uuids)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])

    def test_a_body_whose_top_level_is_not_an_object_answers_400(self):
        for body in ([str(self.vault.uuid)], 42):
            with self.subTest(body=body):
                response = self.client.post(VAULTS_URL, body, JSON)
                self.assertEqual(response.status_code, 400)

    def test_the_list_does_not_grow_a_query_per_vault(self):
        def count(uuids):
            with CaptureQueriesContext(connection) as captured:
                response = self._post(uuids)
            # A request refused before it loads a row costs the same
            # whatever it names.
            self.assertEqual(response.status_code, 200)
            self.assertCountEqual(response.json(), uuids)
            return len(captured.captured_queries)

        few = [str(self.vault.uuid)]
        count(few)  # warm whatever the first request caches
        baseline = count(few)
        many = few + [str(self.shared.uuid)]
        for _ in range(10):
            many.append(str(make_vault(self.user).uuid))
            member = make_vault(self.other_user)
            make_key_wrap(member, self.user)
            many.append(str(member.uuid))
        self.assertEqual(count(many), baseline)

    def test_the_response_is_never_stored_by_a_cache(self):
        response = self._post([str(self.vault.uuid)])
        self.assertIn("no-store", response["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self._post([str(self.vault.uuid)])
        self.assertIn(response.status_code, (302, 401, 403))
