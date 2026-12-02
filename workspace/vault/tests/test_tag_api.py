"""Tags: the list, one tag, creating, changing and deleting.

A tag's colour is plaintext, so its signature is the only thing covering it.
Deleting one an entry carries is a transaction, like deleting a folder: every
carrier arrives re-signed without it, and the server never writes a signature
it did not verify.
"""

import uuid
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from workspace.common.serializers import UNREACHABLE
from workspace.vault.models import AccountIdentity, EntryType, VaultEntry, VaultTag
from workspace.vault.services import removals
from workspace.vault.services import tags as tag_service
from workspace.vault.services.entries import entry_signature_payload
from workspace.vault.services.metadata import tag_metadata_payload, verify_record
from workspace.vault.tests.api import JSON, answer
from workspace.vault.tests.factories import (
    entry_signature,
    make_account,
    make_key_wrap,
    make_vault,
    sealed,
    sign,
    signed_update,
    tag_signature,
)
from workspace.vault.views import tags as tag_views

LIST_URL = "/api/v1/vault/tags"
BATCH_URL = f"{LIST_URL}/batch"
NAME = sealed("AQID")

TAG_KEYS = {"uuid", "vault", "encrypted_name", "color", "metadata_sig", "created_at"}


def stored(tag):
    """Every column of *tag* as the database holds it now."""
    return VaultTag.objects.filter(pk=tag.pk).values().get()


class TagApiCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)

        self.other_user, self.other_signer, self.other_identity = make_account(
            "stranger"
        )
        self.other_vault = make_vault(self.other_user)
        self.other_vault_tag = VaultTag.objects.create(
            vault=self.other_vault,
            encrypted_name="AQEBAAEDdGFn",
            metadata_sig="AXNpZ25hdHVyZQ",
        )

        self.tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )

    def sign_tag(self, body, *, vault=None, signer=None, identity=None):
        payload = tag_metadata_payload(
            tag_uuid=body["uuid"],
            vault_uuid=(vault or self.vault).uuid,
            signer_account_uuid=(identity or self.identity).uuid,
            encrypted_name=body["encrypted_name"],
            color=body["color"],
        )
        return sign(signer or self.signer, payload)

    def signed_tag(
        self,
        *,
        encrypted_name=NAME,
        color="primary",
        vault=None,
        signer=None,
        identity=None,
        tag_uuid=None,
    ):
        body = {
            "uuid": str(tag_uuid or uuid.uuid4()),
            "vault": str((vault or self.vault).uuid),
            "encrypted_name": encrypted_name,
            "color": color,
        }
        body["metadata_sig"] = self.sign_tag(
            body, vault=vault, signer=signer, identity=identity
        )
        return body

    def _create(self, body):
        return self.client.post(LIST_URL, body, JSON)

    def signed_change(self, tag, **changes):
        """*changes*, the signature the tag was read with and its signature
        once they land."""
        signature = tag_signature(self.signer, self.identity, tag, **changes)
        return signed_update(tag, signature, **changes)

    def _patch(self, tag_uuid, body):
        return self.client.patch(f"{LIST_URL}/{tag_uuid}", body, JSON)


class TagListTests(TagApiCase):
    def _listed(self, query=""):
        response = self.client.get(f"{LIST_URL}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return [row["uuid"] for row in response.json()]

    def test_listing_returns_the_tags_of_a_vault_the_caller_can_open(self):
        response = self.client.get(f"{LIST_URL}?vault={self.vault.uuid}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["uuid"] for row in response.json()], [str(self.tag.uuid)])
        self.assertEqual(set(response.json()[0]), TAG_KEYS)

    def test_without_a_vault_every_reachable_tag_comes_back(self):
        second = VaultTag.objects.create(
            vault=make_vault(self.user), encrypted_name=NAME, metadata_sig="AQ"
        )
        make_key_wrap(self.other_vault, self.user)
        self.assertCountEqual(
            self._listed(),
            [str(self.tag.uuid), str(second.uuid), str(self.other_vault_tag.uuid)],
        )

    def test_several_vaults_are_named_repeated_or_separated_by_commas(self):
        second_vault = make_vault(self.user)
        second = VaultTag.objects.create(
            vault=second_vault, encrypted_name=NAME, metadata_sig="AQ"
        )
        VaultTag.objects.create(
            vault=make_vault(self.user), encrypted_name=NAME, metadata_sig="AQ"
        )
        wanted = [str(self.tag.uuid), str(second.uuid)]
        repeated = f"?vault={self.vault.uuid}&vault={second_vault.uuid}"
        commas = f"?vault={self.vault.uuid},{second_vault.uuid}"
        self.assertCountEqual(self._listed(repeated), wanted)
        self.assertCountEqual(self._listed(commas), wanted)

    def test_a_vault_out_of_reach_lists_like_one_that_does_not_exist(self):
        hidden = self.client.get(f"{LIST_URL}?vault={self.other_vault.uuid}")
        absent = self.client.get(f"{LIST_URL}?vault={uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_malformed_vault_filter_answers_400_naming_it(self):
        response = self.client.get(f"{LIST_URL}?vault=not-a-uuid")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["vault"])

    def test_the_list_is_not_paged(self):
        """Small by nature: every tag comes back, whatever `limit` says."""
        for _ in range(55):
            VaultTag.objects.create(
                vault=self.vault, encrypted_name=NAME, metadata_sig="AQ"
            )
        response = self.client.get(f"{LIST_URL}?limit=2&offset=3")
        self.assertEqual(len(response.json()), 56)
        self.assertNotIn("X-Has-More", response)

    def test_the_list_is_never_cached(self):
        self.assertIn("no-store", self.client.get(LIST_URL)["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self.client.get(f"{LIST_URL}?vault={self.vault.uuid}")
        self.assertIn(response.status_code, (302, 401, 403))


class TagReadTests(TagApiCase):
    def test_a_tag_reads_like_its_row_in_the_list(self):
        response = self.client.get(f"{LIST_URL}/{self.tag.uuid}")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), TAG_KEYS)
        self.assertEqual(body["vault"], str(self.vault.uuid))
        self.assertEqual(body["color"], "neutral")
        self.assertTrue(body["created_at"].endswith("Z"), body["created_at"])
        self.assertEqual([body], self.client.get(LIST_URL).json())
        self.assertIn("no-store", response["Cache-Control"])

    def test_a_member_reads_a_tag_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        response = self.client.get(f"{LIST_URL}/{self.other_vault_tag.uuid}")
        self.assertEqual(response.status_code, 200)

    def test_a_tag_out_of_reach_answers_like_one_that_does_not_exist(self):
        hidden = self.client.get(f"{LIST_URL}/{self.other_vault_tag.uuid}")
        absent = self.client.get(f"{LIST_URL}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(list(hidden.json()), ["detail"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )


class TagCreateTests(TagApiCase):
    def test_creating_a_tag_stores_the_signature(self):
        body = self.signed_tag()
        response = self._create(body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            VaultTag.objects.get(uuid=body["uuid"]).metadata_sig, body["metadata_sig"]
        )

    def test_creating_a_tag_holds_what_its_vault_contains(self):
        with mock.patch.object(tag_service, "lock_contents") as lock:
            self.assertEqual(self._create(self.signed_tag()).status_code, 201)
        held = [set(call.args[0]) for call in lock.call_args_list]
        self.assertEqual(held, [{self.vault.pk}])

    def test_the_answer_is_the_tag_as_a_read_returns_it(self):
        body = self.signed_tag(color="#22c55e")
        created = self._create(body).json()
        self.assertEqual(set(created), TAG_KEYS)
        self.assertEqual(created["color"], "#22c55e")
        self.assertEqual(created, self.client.get(f"{LIST_URL}/{body['uuid']}").json())

    def test_a_tag_signed_over_another_colour_is_refused(self):
        body = self.signed_tag(color="primary")
        body["color"] = "error"
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultTag.objects.filter(uuid=body["uuid"]).exists())

    def test_an_unsigned_tag_is_refused(self):
        body = self.signed_tag()
        body["metadata_sig"] = ""
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultTag.objects.filter(uuid=body["uuid"]).exists())

    def test_a_tag_signed_by_another_account_is_refused(self):
        body = self.signed_tag(signer=self.other_signer, identity=self.other_identity)
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultTag.objects.filter(uuid=body["uuid"]).exists())

    def test_a_vault_out_of_reach_is_refused_like_one_that_does_not_exist(self):
        absent_vault = make_vault(self.other_user)
        hidden_body = self.signed_tag(vault=self.other_vault)
        absent_body = self.signed_tag(vault=absent_vault)
        absent_vault.delete()
        tags = VaultTag.objects.count()

        hidden = self._create(hidden_body)
        absent = self._create(absent_body)

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(hidden.json(), {"vault": [str(UNREACHABLE)]})
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(VaultTag.objects.count(), tags)
        self.assertEqual(VaultTag.objects.filter(vault=self.other_vault).count(), 1)

    def test_a_client_supplied_uuid_never_takes_over_an_existing_row(self):
        before = stored(self.other_vault_tag)
        body = self.signed_tag(tag_uuid=self.other_vault_tag.uuid)
        response = self._create(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.other_vault_tag), before)

    def test_a_uuid_taken_in_reach_answers_like_one_taken_out_of_reach(self):
        own = self._create(self.signed_tag(tag_uuid=self.tag.uuid))
        theirs = self._create(self.signed_tag(tag_uuid=self.other_vault_tag.uuid))
        self.assertEqual(
            (own.status_code, own.content), (theirs.status_code, theirs.content)
        )

    def test_a_colour_outside_the_palette_is_refused_under_its_name(self):
        body = self.signed_tag()
        body["color"] = "red; drop"
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["color"])
        self.assertFalse(VaultTag.objects.filter(uuid=body["uuid"]).exists())

    def test_an_account_without_an_active_identity_cannot_create_a_tag(self):
        body = self.signed_tag()
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._create(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertFalse(VaultTag.objects.filter(uuid=body["uuid"]).exists())

    def test_the_answer_is_never_cached(self):
        self.assertIn("no-store", self._create(self.signed_tag())["Cache-Control"])


class TagUpdateTests(TagApiCase):
    def test_recolouring_a_tag_rewrites_its_signature(self):
        body = self.signed_change(self.tag, color="error")
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.tag.refresh_from_db()
        self.assertEqual(self.tag.color, "error")
        self.assertEqual(self.tag.metadata_sig, body["metadata_sig"])
        self.assertEqual(response.json()["color"], "error")
        self.assertEqual(response.json()["metadata_sig"], body["metadata_sig"])

    def test_one_field_leaves_the_other_columns_alone(self):
        before = stored(self.tag)
        body = self.signed_change(self.tag, encrypted_name=sealed("renamed"))
        self.assertEqual(self._patch(self.tag.uuid, body).status_code, 200)
        after = stored(self.tag)
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual(changed, {"encrypted_name", "metadata_sig"})

    def test_both_fields_land_in_one_write(self):
        body = self.signed_change(
            self.tag, encrypted_name=sealed("renamed"), color="#112233"
        )
        self.assertEqual(self._patch(self.tag.uuid, body).status_code, 200)
        self.tag.refresh_from_db()
        self.assertEqual(self.tag.encrypted_name, sealed("renamed"))
        self.assertEqual(self.tag.color, "#112233")

    def test_a_patch_without_a_signature_is_refused(self):
        before = stored(self.tag)
        body = self.signed_change(self.tag, color="error")
        del body["metadata_sig"]
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.tag), before)

    def test_a_patch_without_the_signature_it_read_is_refused(self):
        before = stored(self.tag)
        body = self.signed_change(self.tag, color="error")
        del body["expected_sig"]
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"expected_sig": ["This field is required."]})
        self.assertEqual(stored(self.tag), before)

    def test_a_patch_with_neither_signature_names_both(self):
        before = stored(self.tag)
        response = self._patch(self.tag.uuid, {"color": "error"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {"expected_sig", "metadata_sig"})
        self.assertEqual(stored(self.tag), before)

    def test_a_malformed_expected_signature_is_refused_under_its_name(self):
        before = stored(self.tag)
        for value in ("", "not base64url!", None):
            with self.subTest(value=value):
                body = self.signed_change(self.tag, color="error")
                body["expected_sig"] = value
                response = self._patch(self.tag.uuid, body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["expected_sig"])
        self.assertEqual(stored(self.tag), before)

    def test_recolouring_with_a_signature_over_another_colour_is_refused(self):
        before = stored(self.tag)
        body = self.signed_change(self.tag, color="error")
        body["color"] = "accent"
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.tag), before)

    def test_a_signature_by_another_account_is_refused(self):
        before = stored(self.tag)
        signature = tag_signature(
            self.other_signer, self.other_identity, self.tag, color="error"
        )
        response = self._patch(
            self.tag.uuid, signed_update(self.tag, signature, color="error")
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.tag), before)

    def test_a_patch_made_before_another_write_is_409(self):
        """A stale tab sends the signature it read: the tag no longer
        carries it, whatever the other write changed."""
        stale = VaultTag.objects.get(pk=self.tag.pk)
        first = self.signed_change(self.tag, encrypted_name=sealed("renamed"))
        self.assertEqual(self._patch(self.tag.uuid, first).status_code, 200)
        landed = stored(self.tag)

        response = self._patch(self.tag.uuid, self.signed_change(stale, color="error"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.tag), landed)

    def test_two_tabs_changing_the_same_field_keep_the_first_write(self):
        """The second body, laid over the tag as it is now, gives the very
        record its tab signed: only the signature it read says the tag
        moved."""
        stale = VaultTag.objects.get(pk=self.tag.pk)
        first = self.signed_change(self.tag, color="error")
        self.assertEqual(self._patch(self.tag.uuid, first).status_code, 200)
        landed = stored(self.tag)

        response = self._patch(self.tag.uuid, self.signed_change(stale, color="accent"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.tag), landed)
        self.assertEqual(landed["color"], "error")

    def test_the_current_signature_does_not_carry_a_stale_one_in(self):
        """Naming the signature the tag carries now is half of it: the new
        one still has to cover the tag as it will be stored."""
        stale = VaultTag.objects.get(pk=self.tag.pk)
        first = self.signed_change(self.tag, encrypted_name=sealed("renamed"))
        self.assertEqual(self._patch(self.tag.uuid, first).status_code, 200)
        landed = stored(self.tag)

        body = self.signed_change(stale, color="error")
        body["expected_sig"] = landed["metadata_sig"]
        response = self._patch(self.tag.uuid, body)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.tag), landed)

    def test_a_tag_that_moved_is_409_before_the_signature_is_judged(self):
        VaultTag.objects.filter(pk=self.tag.pk).update(metadata_sig="TU9WRUQ")
        landed = stored(self.tag)
        body = self.signed_change(self.tag, color="error")
        body["metadata_sig"] = "AXNpZ25hdHVyZQ"
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.tag), landed)

    def test_a_write_landing_while_this_one_is_checked_is_409(self):
        body = self.signed_change(self.tag, color="error")
        verify = tag_service.verify_signature

        def verify_then_race(*args, **kwargs):
            verify(*args, **kwargs)
            VaultTag.objects.filter(pk=self.tag.pk).update(
                metadata_sig="UkFDRUQ", encrypted_name=sealed("raced")
            )

        with mock.patch.object(tag_service, "verify_signature", verify_then_race):
            response = self._patch(self.tag.uuid, body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.tag.refresh_from_db()
        self.assertEqual(self.tag.metadata_sig, "UkFDRUQ")
        self.assertEqual(self.tag.encrypted_name, sealed("raced"))
        self.assertEqual(self.tag.color, "neutral")

    def test_a_tag_deleted_while_it_is_checked_answers_like_one_never_there(self):
        body = self.signed_change(self.tag, color="error")
        verify = tag_service.verify_signature

        def verify_then_delete(*args, **kwargs):
            verify(*args, **kwargs)
            VaultTag.objects.filter(pk=self.tag.pk).delete()

        with mock.patch.object(tag_service, "verify_signature", verify_then_delete):
            response = self._patch(self.tag.uuid, body)
        absent = self._patch(uuid.uuid4(), body)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )

    def test_a_tag_out_of_reach_answers_like_one_that_does_not_exist(self):
        before = stored(self.other_vault_tag)
        body = self.signed_change(self.other_vault_tag, color="error")
        hidden = self._patch(self.other_vault_tag.uuid, body)
        absent = self._patch(uuid.uuid4(), body)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(stored(self.other_vault_tag), before)

    def test_a_body_naming_another_vault_moves_nothing(self):
        """`vault` and `uuid` are not read on a change."""
        mine = make_vault(self.user)
        body = self.signed_change(self.tag, color="error")
        body |= {"vault": str(mine.uuid), "uuid": str(uuid.uuid4())}
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["vault"], str(self.vault.uuid))
        self.tag.refresh_from_db()
        self.assertEqual(self.tag.vault_id, self.vault.pk)

    def test_a_tag_signed_into_another_vault_of_ones_own_is_refused(self):
        before = stored(self.tag)
        mine = make_vault(self.user)
        moved = VaultTag.objects.get(pk=self.tag.pk)
        moved.vault = mine
        body = self.signed_change(moved, color="error")
        body["vault"] = str(mine.uuid)
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.tag), before)

    def test_an_account_no_longer_active_cannot_change_a_tag(self):
        before = stored(self.tag)
        body = self.signed_change(self.tag, color="error")
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._patch(self.tag.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.tag), before)

    def test_the_answer_is_never_cached(self):
        response = self._patch(
            self.tag.uuid, self.signed_change(self.tag, color="error")
        )
        self.assertIn("no-store", response["Cache-Control"])


class TagRemovalCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.tag = self._tag("t")
        self.loose = self._tag("loose")
        self.carriers = [self._entry(i, [self.tag]) for i in range(2)]
        VaultEntry.objects.filter(pk=self.carriers[1].pk).update(
            deleted_at=timezone.now()
        )

    def _tag(self, label, vault=None):
        return VaultTag.objects.create(
            vault=vault or self.vault, encrypted_name=sealed(label), metadata_sig="AQ"
        )

    def _entry(self, index, tags=(), vault=None):
        entry = VaultEntry.objects.create(
            vault=vault or self.vault,
            type=EntryType.LOGIN,
            encrypted_name=sealed(f"n{index}"),
            metadata_sig="AQ",
        )
        entry.tags.set(tags)
        return entry

    def resigned(self, entry, without=None, *, signer=None, identity=None):
        """The entry as it will be stored: without the tags that go."""
        gone = {tag.pk for tag in (without or [self.tag])}
        stored_entry = VaultEntry.objects.get(pk=entry.pk)
        signature = entry_signature(
            signer or self.signer,
            identity or self.identity,
            stored_entry,
            tags=[tag.uuid for tag in stored_entry.tags.all() if tag.pk not in gone],
        )
        return {"uuid": str(entry.uuid), "metadata_sig": signature}

    def _batch(self, tags, entries, **extra):
        body = {
            "action": "delete",
            "uuids": [str(tag.uuid) for tag in tags],
            "data": {"entries": entries},
        }
        body.update(extra)
        return self.client.post(BATCH_URL, body, JSON)

    def assertNothingRemoved(self):
        self.assertTrue(VaultTag.objects.filter(pk=self.tag.pk).exists())
        self.assertEqual(set(self.tag.entries.all()), set(self.carriers))
        for entry in self.carriers:
            self.assertEqual(VaultEntry.objects.get(pk=entry.pk).metadata_sig, "AQ")


class TagDeleteTests(TagRemovalCase):
    """``DELETE /tags/{uuid}``: a tag no entry carries."""

    def _delete(self, tag_uuid):
        return self.client.delete(f"{LIST_URL}/{tag_uuid}")

    def test_a_tag_no_entry_carries_is_deleted(self):
        response = self._delete(self.loose.uuid)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(VaultTag.objects.filter(pk=self.loose.pk).exists())
        self.assertNothingRemoved()

    def test_an_entry_tagged_while_the_request_waited_for_the_vault_holds_the_tag(
        self,
    ):
        """The carriers are read once the vault is held, and for which vault
        is what SQLite can pin: it locks nothing on `select_for_update`."""
        held = []

        def hold(vault_ids):
            held.append(set(vault_ids))
            self._entry(7, [self.loose])

        with mock.patch.object(removals, "lock_contents", hold):
            response = self._delete(self.loose.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(held, [{self.vault.pk}])
        self.assertTrue(VaultTag.objects.filter(pk=self.loose.pk).exists())

    def test_a_tag_whose_uuid_now_names_one_of_another_vault_is_absent(self):
        """A uuid is the client's and unique across vaults: deleted here and
        minted again elsewhere between the lookup and the deletion, it names
        a tag that is not the caller's to delete."""
        absent = self._delete(uuid.uuid4())
        elsewhere = make_vault(make_account("stranger")[0])
        delete = tag_views.delete_tags
        named = self.loose.uuid

        def reappear_elsewhere_then_delete(identity, tags, resigned):
            VaultTag.objects.filter(pk=named).delete()
            VaultTag.objects.create(
                uuid=named, vault=elsewhere, encrypted_name=NAME, metadata_sig="AQ"
            )
            return delete(identity, tags, resigned)

        with mock.patch.object(
            tag_views, "delete_tags", reappear_elsewhere_then_delete
        ):
            response = self._delete(named)

        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )
        self.assertEqual(VaultTag.objects.get(pk=named).vault_id, elsewhere.pk)

    def test_a_tag_an_entry_carries_is_refused(self):
        response = self._delete(self.tag.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingRemoved()

    def test_a_trashed_carrier_holds_its_tag_too(self):
        """deleted_at is a view: the tag is still in the entry's signature."""
        self.carriers[0].tags.clear()
        response = self._delete(self.tag.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(VaultTag.objects.filter(pk=self.tag.pk).exists())
        self.assertEqual(list(self.tag.entries.all()), [self.carriers[1]])

    def test_a_tag_out_of_reach_answers_like_one_that_does_not_exist(self):
        stranger, _, _ = make_account("stranger")
        theirs = self._tag("x", make_vault(stranger))
        hidden = self._delete(theirs.uuid)
        absent = self._delete(uuid.uuid4())
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(VaultTag.objects.filter(pk=theirs.pk).exists())

    def test_a_carried_tag_out_of_reach_answers_404_not_409(self):
        """409 is an answer only an existing tag can earn."""
        stranger, _, _ = make_account("stranger")
        self.client.force_login(stranger)
        hidden = self._delete(self.tag.uuid)
        absent = self._delete(uuid.uuid4())
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertNothingRemoved()

    def test_an_account_without_an_active_identity_cannot_delete(self):
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._delete(self.loose.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(VaultTag.objects.filter(pk=self.loose.pk).exists())

    def test_no_account_is_one_refusal_whatever_the_tag_carries(self):
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        loose = self._delete(self.loose.uuid)
        carried = self._delete(self.tag.uuid)
        self.assertEqual(
            (carried.status_code, carried.content), (loose.status_code, loose.content)
        )
        self.assertNothingRemoved()

    def test_without_an_account_a_tag_out_of_reach_still_answers_404(self):
        stranger = make_account("stranger")[0]
        theirs = self._tag("x", make_vault(stranger))
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        hidden = self._delete(theirs.uuid)
        absent = self._delete(uuid.uuid4())
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(VaultTag.objects.filter(pk=theirs.pk).exists())

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self._delete(self.loose.uuid)
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertTrue(VaultTag.objects.filter(pk=self.loose.pk).exists())


class TagBatchDeleteTests(TagRemovalCase):
    """``POST /tags/batch``: tags and the entries that lose them."""

    def _verifies(self, entry):
        stored_entry = VaultEntry.objects.get(pk=entry.pk)
        verify_record(
            entry_signature_payload(
                stored_entry,
                signer_account_uuid=self.identity.uuid,
                tag_uuids=list(stored_entry.tags.values_list("uuid", flat=True)),
                fields=dict(
                    stored_entry.fields.values_list("field_id", "encrypted_value")
                ),
            ),
            self.identity.sig_public,
            stored_entry.metadata_sig,
        )

    def test_removes_the_tag_and_keeps_every_signature_valid(self):
        response = self._batch([self.tag], [self.resigned(e) for e in self.carriers])
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(VaultTag.objects.filter(pk=self.tag.pk).exists())
        self.assertTrue(VaultTag.objects.filter(pk=self.loose.pk).exists())
        for entry in self.carriers:
            self.assertEqual(VaultEntry.objects.get(pk=entry.pk).tags.count(), 0)
            self._verifies(entry)

    def test_a_trashed_carrier_stays_in_the_trash(self):
        stamp = VaultEntry.objects.get(pk=self.carriers[1].pk).deleted_at
        response = self._batch([self.tag], [self.resigned(e) for e in self.carriers])
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            VaultEntry.objects.get(pk=self.carriers[1].pk).deleted_at, stamp
        )
        self.assertIsNone(VaultEntry.objects.get(pk=self.carriers[0].pk).deleted_at)

    def test_deleting_a_tag_leaves_the_edit_date_of_its_carriers_alone(self):
        """Losing a tag re-signs the entry and edits nothing of it: a list
        ordered by `updated_at` must not move when a tag goes away."""
        before = {
            e.pk: e.updated_at for e in VaultEntry.objects.filter(vault=self.vault)
        }
        response = self._batch([self.tag], [self.resigned(e) for e in self.carriers])
        self.assertEqual(response.status_code, 204)
        for entry in self.carriers:
            self.assertEqual(
                VaultEntry.objects.get(pk=entry.pk).updated_at, before[entry.pk]
            )

    def test_several_tags_go_in_one_batch(self):
        second = self._tag("second")
        other_carrier = self._entry(5, [second])
        entries = [
            self.resigned(entry, [self.tag, second])
            for entry in [*self.carriers, other_carrier]
        ]
        response = self._batch([self.tag, second, self.loose], entries)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultTag.objects.filter(vault=self.vault).exists())
        for entry in [*self.carriers, other_carrier]:
            self._verifies(entry)

    def test_an_entry_carrying_two_of_the_tags_is_signed_once_without_both(self):
        second = self._tag("second")
        kept = self._tag("kept")
        both = self._entry(5, [self.tag, second, kept])
        entries = [
            self.resigned(entry, [self.tag, second]) for entry in [*self.carriers, both]
        ]
        response = self._batch([self.tag, second], entries)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            VaultTag.objects.filter(pk__in=[self.tag.pk, second.pk]).exists()
        )
        self.assertEqual(list(both.tags.all()), [kept])
        self._verifies(both)

    def test_an_entry_signed_without_only_one_of_its_two_tags_is_refused(self):
        second = self._tag("second")
        both = self._entry(5, [self.tag, second])
        entries = [self.resigned(entry) for entry in [*self.carriers, both]]
        response = self._batch([self.tag, second], entries)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["data"])
        self.assertEqual(VaultTag.objects.filter(vault=self.vault).count(), 3)
        self.assertEqual(both.tags.count(), 2)
        for entry in [*self.carriers, both]:
            self.assertEqual(VaultEntry.objects.get(pk=entry.pk).metadata_sig, "AQ")
            self.assertTrue(entry.tags.filter(pk=self.tag.pk).exists())

    def test_a_tag_no_entry_carries_needs_no_entries(self):
        response = self._batch([self.loose], [])
        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultTag.objects.filter(pk=self.loose.pk).exists())

    def test_an_incomplete_set_is_409_and_changes_nothing(self):
        response = self._batch([self.tag], [self.resigned(self.carriers[1])])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingRemoved()

    def test_a_set_without_the_trashed_carrier_is_409(self):
        response = self._batch([self.tag], [self.resigned(self.carriers[0])])
        self.assertEqual(response.status_code, 409)
        self.assertNothingRemoved()

    def test_a_bad_signature_is_400_and_rolls_back_the_earlier_writes(self):
        """Every position in turn: whichever carrier is written first, the
        refusal of the other must take that write back."""
        for tampered in range(len(self.carriers)):
            with self.subTest(tampered=tampered):
                entries = [self.resigned(e) for e in self.carriers]
                entries[tampered]["metadata_sig"] = sign(
                    self.signer, {"v": 1, "type": "x"}
                )
                response = self._batch([self.tag], entries)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["data"])
                self.assertEqual(list(response.json()["data"]), ["entries"])
                self.assertNothingRemoved()

    def test_entries_signed_by_another_account_are_refused(self):
        signer, identity = make_account("stranger")[1:]
        entries = [
            self.resigned(e, signer=signer, identity=identity) for e in self.carriers
        ]
        self.assertEqual(self._batch([self.tag], entries).status_code, 400)
        self.assertNothingRemoved()

    def test_an_entry_rewritten_after_it_was_read_is_409_and_changes_nothing(self):
        entries = [self.resigned(e) for e in self.carriers]
        verify = removals.verify_signature
        moved = []

        def verify_then_race(payload, identity, signature):
            verify(payload, identity, signature)
            if not moved:
                moved.append(payload["entry_uuid"])
                VaultEntry.objects.filter(pk=uuid.UUID(str(moved[0]))).update(
                    metadata_sig="ZZ"
                )

        with mock.patch.object(removals, "verify_signature", verify_then_race):
            # The race hits the first carrier read; the write meets a row that
            # no longer holds the signature it was verified against.
            response = self._batch([self.tag], entries)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(moved)
        self.assertTrue(VaultTag.objects.filter(pk=self.tag.pk).exists())
        self.assertEqual(self.tag.entries.count(), 2)
        stored_sigs = set(VaultEntry.objects.values_list("metadata_sig", flat=True))
        self.assertFalse(stored_sigs & {item["metadata_sig"] for item in entries})

    def test_an_entry_tagged_after_the_carriers_were_read_is_409(self):
        """Its signature covers the tag, so cascading its link away would
        leave it signed over a tag set it no longer has."""
        entries = [self.resigned(e) for e in self.carriers]
        verify = removals.verify_signature
        late = []

        def verify_then_tag(payload, identity, signature):
            verify(payload, identity, signature)
            if not late:
                late.append(self._entry(7, [self.tag]))

        with mock.patch.object(removals, "verify_signature", verify_then_tag):
            response = self._batch([self.tag], entries)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(late)
        # The late link was written inside the request's transaction, so the
        # rollback takes it too; what matters is that the carriers kept theirs.
        self.assertNothingRemoved()

    def test_an_extra_entry_of_another_vault_is_409_like_an_unknown_one(self):
        stranger, _, _ = make_account("stranger")
        foreign = self._entry(8, vault=make_vault(stranger))
        entries = [self.resigned(e) for e in self.carriers]
        hidden = self._batch(
            [self.tag], [*entries, {"uuid": str(foreign.uuid), "metadata_sig": "AQ"}]
        )
        absent = self._batch(
            [self.tag], [*entries, {"uuid": str(uuid.uuid4()), "metadata_sig": "AQ"}]
        )
        self.assertEqual(hidden.status_code, 409)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertNothingRemoved()
        self.assertEqual(VaultEntry.objects.get(pk=foreign.pk).metadata_sig, "AQ")

    def test_an_extra_entry_that_does_not_carry_the_tag_is_409(self):
        bystander = self._entry(8)
        entries = [self.resigned(e) for e in [*self.carriers, bystander]]
        self.assertEqual(self._batch([self.tag], entries).status_code, 409)
        self.assertNothingRemoved()
        self.assertEqual(VaultEntry.objects.get(pk=bystander.pk).metadata_sig, "AQ")

    def test_a_tag_out_of_reach_answers_like_one_that_does_not_exist(self):
        stranger, _, _ = make_account("stranger")
        theirs = self._tag("x", make_vault(stranger))
        absent_uuid = uuid.uuid4()
        hidden = self._batch([theirs], [])
        absent = self.client.post(
            BATCH_URL,
            {"action": "delete", "uuids": [str(absent_uuid)], "data": {"entries": []}},
            JSON,
        )
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["uuids"])
        self.assertEqual(answer(hidden, theirs.uuid), answer(absent, absent_uuid))
        self.assertTrue(VaultTag.objects.filter(pk=theirs.pk).exists())

    def test_one_tag_out_of_reach_deletes_none_of_them(self):
        stranger, _, _ = make_account("stranger")
        theirs = self._tag("x", make_vault(stranger))
        response = self._batch(
            [self.tag, theirs], [self.resigned(e) for e in self.carriers]
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])
        self.assertNothingRemoved()
        self.assertTrue(VaultTag.objects.filter(pk=theirs.pk).exists())

    def test_a_stranger_cannot_delete_the_tag(self):
        stranger, _, _ = make_account("stranger")
        self.client.force_login(stranger)
        response = self._batch([self.tag], [])
        self.assertEqual(response.status_code, 400)
        self.assertNothingRemoved()

    def test_more_than_500_carriers_is_400(self):
        entries = [
            {"uuid": f"00000000-0000-7000-8000-{i:012d}", "metadata_sig": "AQ"}
            for i in range(501)
        ]
        response = self._batch([self.tag], entries)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["data"])
        self.assertNothingRemoved()

    def test_an_entry_listed_twice_is_refused(self):
        entries = [self.resigned(e) for e in self.carriers]
        response = self._batch([self.tag], [*entries, entries[0]])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["data"])
        self.assertNothingRemoved()

    def test_a_tag_listed_twice_is_refused(self):
        response = self._batch(
            [self.tag, self.tag], [self.resigned(e) for e in self.carriers]
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])
        self.assertNothingRemoved()

    def test_an_unknown_action_is_refused_under_its_name(self):
        response = self._batch(
            [self.tag], [self.resigned(e) for e in self.carriers], action="merge"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["action"])
        self.assertNothingRemoved()

    def test_an_account_without_an_active_identity_cannot_delete(self):
        entries = [self.resigned(e) for e in self.carriers]
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._batch([self.tag], entries)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingRemoved()

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self._batch([self.loose], [])
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertTrue(VaultTag.objects.filter(pk=self.loose.pk).exists())
