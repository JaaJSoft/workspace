"""The two lists of entries: those out of the trash, and the trash.

Names are ciphertext, so the filters are the ones the server can read: the
vault, the folder, the tags, the favourite, the type, the dates. Each list
starts from the vaults the caller can open, so a filter naming a row out of
reach narrows to nothing, like one naming a row that does not exist.
"""

import uuid
from datetime import UTC, datetime, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.users.services.settings import set_setting
from workspace.vault.models import (
    EntryField,
    EntryType,
    VaultEntry,
    VaultFolder,
    VaultTag,
)
from workspace.vault.tests.factories import (
    make_account,
    make_key_wrap,
    make_vault,
    sealed,
)

LIST_URL = "/api/v1/vault/entries"
TRASH_URL = f"{LIST_URL}/trash"
NAME = sealed("AQID")


class EntryListingCase(TestCase):
    def setUp(self):
        self.user, _, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.other_user = make_account("stranger")[0]
        self.other_vault = make_vault(self.other_user)
        self.clock = timezone.now() - timedelta(days=1)

    def _entry(self, vault=None, *, tags=(), trashed=False, **overrides):
        """A stored entry, each one created a minute after the last."""
        entry = VaultEntry.objects.create(
            vault=vault or self.vault,
            type=EntryType.LOGIN,
            encrypted_name=NAME,
            metadata_sig="AQ",
            **overrides,
        )
        self.clock += timedelta(minutes=1)
        VaultEntry.objects.filter(pk=entry.pk).update(
            created_at=self.clock,
            updated_at=self.clock,
            deleted_at=self.clock if trashed else None,
        )
        entry.tags.set(tags)
        return entry

    def _folder(self, vault=None):
        return VaultFolder.objects.create(
            vault=vault or self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )

    def _tag(self, vault=None):
        return VaultTag.objects.create(
            vault=vault or self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )

    def listed(self, query="", url=LIST_URL):
        response = self.client.get(f"{url}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return [row["uuid"] for row in response.json()]

    def uuids(self, *entries):
        return [str(entry.uuid) for entry in entries]

    def assertRefused(self, query, name, url=LIST_URL):
        response = self.client.get(f"{url}{query}")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(list(response.json()), [name])


class EntryListTests(EntryListingCase):
    # --- what is listed ---------------------------------------------------

    def test_the_trash_is_not_listed(self):
        live = self._entry()
        self._entry(trashed=True)
        self.assertEqual(self.listed(), self.uuids(live))
        self.assertEqual(self.listed(f"?vault={self.vault.uuid}"), self.uuids(live))

    def test_a_trashed_parameter_brings_nothing_back(self):
        """The trash has a list of its own: a stray `trashed` is not read."""
        live = self._entry()
        self._entry(trashed=True)
        self.assertEqual(self.listed("?trashed=true"), self.uuids(live))

    def test_an_entry_lists_as_it_reads(self):
        folder = self._folder()
        entry = self._entry(folder=folder, tags=[self._tag(), self._tag()])
        EntryField.objects.create(
            entry=entry, field_id="password", encrypted_value=sealed("Ag")
        )
        [row] = self.client.get(LIST_URL).json()
        self.assertEqual(row, self.client.get(f"{LIST_URL}/{entry.uuid}").json())
        self.assertEqual(row["fields"], {"password": sealed("Ag")})
        self.assertEqual(row["tags"], sorted(row["tags"]))
        self.assertEqual(len(row["tags"]), 2)
        self.assertEqual(row["folder"], str(folder.uuid))
        self.assertTrue(row["created_at"].endswith("Z"), row["created_at"])

    def test_the_newest_entry_comes_first(self):
        first, second, third = self._entry(), self._entry(), self._entry()
        self.assertEqual(self.listed(), self.uuids(third, second, first))

    def test_the_list_is_never_cached(self):
        self.assertIn("no-store", self.client.get(LIST_URL)["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self.client.get(f"{LIST_URL}?vault={self.vault.uuid}")
        self.assertIn(response.status_code, (302, 401, 403))

    def test_a_caller_with_no_account_reads_an_empty_list(self):
        self._entry(self.other_vault)
        nobody, _, identity = make_account("nobody")
        identity.delete()
        self.client.force_login(nobody)
        self.assertEqual(self.listed(), [])
        self.assertEqual(self.listed(url=TRASH_URL), [])

    # --- vault ------------------------------------------------------------

    def test_without_a_vault_every_reachable_entry_comes_back(self):
        mine = self._entry()
        second = self._entry(make_vault(self.user))
        shared_vault = make_vault(self.other_user)
        make_key_wrap(shared_vault, self.user)
        shared = self._entry(shared_vault)
        self._entry(self.other_vault)
        self.assertEqual(self.listed(), self.uuids(shared, second, mine))

    def test_one_vault_narrows_to_its_entries(self):
        mine = self._entry()
        self._entry(make_vault(self.user))
        self.assertEqual(self.listed(f"?vault={self.vault.uuid}"), self.uuids(mine))

    def test_several_vaults_are_named_repeated_or_separated_by_commas(self):
        second_vault = make_vault(self.user)
        first, second = self._entry(), self._entry(second_vault)
        self._entry(make_vault(self.user))
        wanted = self.uuids(second, first)
        repeated = f"?vault={self.vault.uuid}&vault={second_vault.uuid}"
        commas = f"?vault={self.vault.uuid},{second_vault.uuid}"
        self.assertEqual(self.listed(repeated), wanted)
        self.assertEqual(self.listed(commas), wanted)

    def test_a_vault_out_of_reach_lists_like_one_that_does_not_exist(self):
        self._entry()
        self._entry(self.other_vault)
        hidden = self.client.get(f"{LIST_URL}?vault={self.other_vault.uuid}")
        absent = self.client.get(f"{LIST_URL}?vault={uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content, hidden["X-Has-More"]),
            (absent.status_code, absent.content, absent["X-Has-More"]),
        )

    def test_a_vault_out_of_reach_named_with_one_in_reach_adds_nothing(self):
        mine = self._entry()
        self._entry(self.other_vault)
        query = f"?vault={self.vault.uuid}&vault={self.other_vault.uuid}"
        self.assertEqual(self.listed(query), self.uuids(mine))

    def test_a_malformed_vault_answers_400_naming_it(self):
        self.assertRefused("?vault=not-a-uuid", "vault")
        self.assertRefused(f"?vault={self.vault.uuid},nope", "vault")

    # --- folder -----------------------------------------------------------

    def test_the_folder_filter_takes_a_folder_none_or_both(self):
        folder, elsewhere = self._folder(), self._folder()
        filed = self._entry(folder=folder)
        other = self._entry(folder=elsewhere)
        loose = self._entry()
        self.assertEqual(self.listed(f"?folder={folder.uuid}"), self.uuids(filed))
        self.assertEqual(self.listed("?folder=none"), self.uuids(loose))
        self.assertEqual(
            self.listed(f"?folder={folder.uuid},none"), self.uuids(loose, filed)
        )
        self.assertEqual(
            self.listed(f"?folder={folder.uuid}&folder={elsewhere.uuid}"),
            self.uuids(other, filed),
        )

    def test_a_folder_out_of_reach_lists_like_one_that_does_not_exist(self):
        theirs = self._folder(self.other_vault)
        self._entry(self.other_vault, folder=theirs)
        self._entry()
        hidden = self.client.get(f"{LIST_URL}?folder={theirs.uuid}")
        absent = self.client.get(f"{LIST_URL}?folder={uuid.uuid4()}")
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_malformed_folder_answers_400_naming_it(self):
        self.assertRefused("?folder=nope", "folder")

    # --- tag --------------------------------------------------------------

    def test_the_tag_filter_matches_any_of_the_tags_named(self):
        red, blue, green = self._tag(), self._tag(), self._tag()
        only_red = self._entry(tags=[red])
        only_blue = self._entry(tags=[blue])
        self._entry(tags=[green])
        self._entry()
        self.assertEqual(self.listed(f"?tag={red.uuid}"), self.uuids(only_red))
        self.assertEqual(
            self.listed(f"?tag={red.uuid}&tag={blue.uuid}"),
            self.uuids(only_blue, only_red),
        )
        self.assertEqual(
            self.listed(f"?tag={red.uuid},{blue.uuid}"), self.uuids(only_blue, only_red)
        )

    def test_an_entry_carrying_two_of_the_tags_named_is_listed_once(self):
        red, blue = self._tag(), self._tag()
        both = self._entry(tags=[red, blue])
        self.assertEqual(
            self.listed(f"?tag={red.uuid}&tag={blue.uuid}"), self.uuids(both)
        )

    def test_tag_none_lists_the_entries_without_a_tag(self):
        red = self._tag()
        tagged = self._entry(tags=[red])
        bare = self._entry()
        self.assertEqual(self.listed("?tag=none"), self.uuids(bare))
        self.assertEqual(self.listed(f"?tag=none,{red.uuid}"), self.uuids(bare, tagged))

    def test_a_tag_out_of_reach_lists_like_one_that_does_not_exist(self):
        theirs = self._tag(self.other_vault)
        self._entry(self.other_vault, tags=[theirs])
        self._entry()
        hidden = self.client.get(f"{LIST_URL}?tag={theirs.uuid}")
        absent = self.client.get(f"{LIST_URL}?tag={uuid.uuid4()}")
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_malformed_tag_answers_400_naming_it(self):
        self.assertRefused("?tag=nope", "tag")

    # --- favourite and type -----------------------------------------------

    def test_favorite_has_three_states(self):
        starred = self._entry(is_favorite=True)
        plain = self._entry()
        self.assertEqual(self.listed(), self.uuids(plain, starred))
        self.assertEqual(self.listed("?favorite=true"), self.uuids(starred))
        self.assertEqual(self.listed("?favorite=false"), self.uuids(plain))

    def test_a_favorite_that_is_neither_true_nor_false_answers_400(self):
        """`favorite=false` must not turn the filter on, and a typo must not
        list every entry as if nothing had been asked."""
        self._entry(is_favorite=True)
        for value in ("maybe", "2", "none", "tru"):
            with self.subTest(value=value):
                self.assertRefused(f"?favorite={value}", "favorite")

    def test_the_type_filter_takes_the_types_the_server_knows(self):
        entry = self._entry()
        self.assertEqual(self.listed("?type=login"), self.uuids(entry))
        self.assertRefused("?type=ghost", "type")

    def test_distinct_filters_narrow_together(self):
        folder, red = self._folder(), self._tag()
        wanted = self._entry(folder=folder, tags=[red], is_favorite=True)
        self._entry(folder=folder, tags=[red])
        self._entry(folder=folder, is_favorite=True)
        self._entry(tags=[red], is_favorite=True)
        self._entry(make_vault(self.user), is_favorite=True)
        query = (
            f"?vault={self.vault.uuid}&folder={folder.uuid}"
            f"&tag={red.uuid}&favorite=true&type=login"
        )
        self.assertEqual(self.listed(query), self.uuids(wanted))

    def test_an_unknown_parameter_is_ignored(self):
        entry = self._entry()
        self.assertEqual(self.listed("?color=blue&q=secret"), self.uuids(entry))

    # --- ordering ---------------------------------------------------------

    def test_ordering_takes_the_two_dates_either_way(self):
        first, second, third = self._entry(), self._entry(), self._entry()
        # Edited in another order than created.
        for minutes, entry in enumerate((second, third, first)):
            VaultEntry.objects.filter(pk=entry.pk).update(
                updated_at=self.clock + timedelta(minutes=minutes + 1)
            )
        self.assertEqual(
            self.listed("?ordering=created_at"), self.uuids(first, second, third)
        )
        self.assertEqual(
            self.listed("?ordering=-created_at"), self.uuids(third, second, first)
        )
        self.assertEqual(
            self.listed("?ordering=updated_at"), self.uuids(second, third, first)
        )
        self.assertEqual(
            self.listed("?ordering=-updated_at"), self.uuids(first, third, second)
        )

    def test_an_ordering_the_list_does_not_declare_answers_400(self):
        self._entry()
        for value in ("encrypted_name", "deleted_at", "-deleted_at", "created_at,uuid"):
            with self.subTest(value=value):
                self.assertRefused(f"?ordering={value}", "ordering")

    def test_entries_tied_on_the_date_keep_one_order_across_pages(self):
        entries = [self._entry() for _ in range(6)]
        VaultEntry.objects.filter(pk__in=[e.pk for e in entries]).update(
            created_at=self.clock, updated_at=self.clock
        )
        for ordering in ("", "&ordering=updated_at", "&ordering=-created_at"):
            with self.subTest(ordering=ordering):
                paged = [
                    uuid_
                    for offset in (0, 2, 4)
                    for uuid_ in self.listed(f"?limit=2&offset={offset}{ordering}")
                ]
                whole = self.listed(f"?limit=6{ordering}")
                self.assertCountEqual(whole, self.uuids(*entries))
                self.assertEqual(paged, whole)

    # --- paging -----------------------------------------------------------

    def test_a_page_holds_fifty_entries_unless_asked_otherwise(self):
        entries = [self._entry() for _ in range(51)]
        first = self.client.get(LIST_URL)
        self.assertEqual(len(first.json()), 50)
        self.assertEqual(first["X-Has-More"], "true")
        rest = self.client.get(f"{LIST_URL}?offset=50")
        self.assertEqual([row["uuid"] for row in rest.json()], self.uuids(entries[0]))
        self.assertEqual(rest["X-Has-More"], "false")

    def test_limit_and_offset_cut_the_list(self):
        entries = [self._entry() for _ in range(5)]
        newest_first = self.uuids(*reversed(entries))
        page = self.client.get(f"{LIST_URL}?limit=2&offset=1")
        self.assertEqual([row["uuid"] for row in page.json()], newest_first[1:3])
        self.assertEqual(page["X-Has-More"], "true")
        last = self.client.get(f"{LIST_URL}?limit=2&offset=3")
        self.assertEqual([row["uuid"] for row in last.json()], newest_first[3:])
        self.assertEqual(last["X-Has-More"], "false")
        past = self.client.get(f"{LIST_URL}?limit=2&offset=5")
        self.assertEqual(past.json(), [])
        self.assertEqual(past["X-Has-More"], "false")

    def test_the_filters_apply_before_the_page_is_cut(self):
        starred = [self._entry(is_favorite=True) for _ in range(3)]
        for _ in range(3):
            self._entry()
        page = self.client.get(f"{LIST_URL}?favorite=true&limit=2")
        self.assertEqual(
            [row["uuid"] for row in page.json()], self.uuids(starred[2], starred[1])
        )
        self.assertEqual(page["X-Has-More"], "true")

    def test_a_limit_or_an_offset_out_of_range_answers_400_naming_it(self):
        self.assertRefused("?limit=0", "limit")
        self.assertRefused("?limit=1001", "limit")
        self.assertRefused("?limit=ten", "limit")
        self.assertRefused("?offset=-1", "offset")
        self.assertEqual(self.client.get(f"{LIST_URL}?limit=1000").status_code, 200)

    def test_the_total_is_announced_only_when_asked(self):
        for _ in range(3):
            self._entry()
        self._entry(trashed=True)
        self.assertNotIn("X-Total-Count", self.client.get(f"{LIST_URL}?limit=1"))
        counted = self.client.get(f"{LIST_URL}?limit=1&count=true")
        self.assertEqual(counted["X-Total-Count"], "3")
        self.assertEqual(len(counted.json()), 1)

    # --- cost -------------------------------------------------------------

    def _query_count(self, url):
        with CaptureQueriesContext(connection) as captured:
            self.client.get(url)
        return len(captured.captured_queries)

    def test_the_listing_does_not_grow_a_query_per_entry(self):
        """Two measurements rather than one pinned number: the absolute count
        moves with whatever Django has already cached in the process, so only
        its invariance under a growing result set means anything."""
        tag = self._tag()
        url = f"{LIST_URL}?vault={self.vault.uuid}"

        def add(count):
            for _ in range(count):
                entry = self._entry(tags=[tag], folder=self._folder())
                EntryField.objects.create(
                    entry=entry, field_id="password", encrypted_value="Ag"
                )

        add(2)
        self._query_count(url)  # warm whatever the first request caches
        with_two = self._query_count(url)
        add(20)
        self.assertEqual(len(self.client.get(url).json()), 22)
        self.assertEqual(self._query_count(url), with_two)


class TrashListTests(EntryListingCase):
    def test_only_the_trash_is_listed(self):
        self._entry()
        trashed = self._entry(trashed=True)
        self.assertEqual(self.listed(url=TRASH_URL), self.uuids(trashed))

    def test_a_trashed_entry_lists_as_it_reads(self):
        entry = self._entry(trashed=True, tags=[self._tag()])
        EntryField.objects.create(
            entry=entry, field_id="password", encrypted_value=sealed("Ag")
        )
        [row] = self.client.get(TRASH_URL).json()
        self.assertEqual(row, self.client.get(f"{LIST_URL}/{entry.uuid}").json())
        self.assertTrue(row["deleted_at"].endswith("Z"), row["deleted_at"])

    def test_the_last_entry_trashed_comes_first(self):
        first, second, third = (self._entry() for _ in range(3))
        # Trashed in another order than created.
        for minutes, entry in enumerate((second, first, third)):
            VaultEntry.objects.filter(pk=entry.pk).update(
                deleted_at=self.clock + timedelta(minutes=minutes + 1)
            )
        self.assertEqual(self.listed(url=TRASH_URL), self.uuids(third, first, second))
        self.assertEqual(
            self.listed("?ordering=-deleted_at", TRASH_URL),
            self.uuids(third, first, second),
        )
        self.assertEqual(
            self.listed("?ordering=deleted_at", TRASH_URL),
            self.uuids(second, first, third),
        )
        self.assertEqual(
            self.listed("?ordering=created_at", TRASH_URL),
            self.uuids(first, second, third),
        )

    def test_an_ordering_the_trash_does_not_declare_answers_400(self):
        self.assertRefused("?ordering=encrypted_name", "ordering", TRASH_URL)

    def test_the_filters_of_the_list_apply_to_the_trash(self):
        folder, red = self._folder(), self._tag()
        second_vault = make_vault(self.user)
        wanted = self._entry(trashed=True, folder=folder, tags=[red], is_favorite=True)
        loose = self._entry(trashed=True)
        elsewhere = self._entry(second_vault, trashed=True)
        self._entry(folder=folder, tags=[red], is_favorite=True)
        self.assertEqual(
            self.listed(f"?vault={self.vault.uuid}", TRASH_URL),
            self.uuids(loose, wanted),
        )
        self.assertEqual(
            self.listed(f"?vault={second_vault.uuid}", TRASH_URL),
            self.uuids(elsewhere),
        )
        self.assertEqual(
            self.listed(f"?folder={folder.uuid}", TRASH_URL), self.uuids(wanted)
        )
        self.assertEqual(
            self.listed("?folder=none", TRASH_URL), self.uuids(elsewhere, loose)
        )
        self.assertEqual(self.listed(f"?tag={red.uuid}", TRASH_URL), self.uuids(wanted))
        self.assertEqual(
            self.listed("?tag=none", TRASH_URL), self.uuids(elsewhere, loose)
        )
        self.assertEqual(self.listed("?favorite=true", TRASH_URL), self.uuids(wanted))
        self.assertRefused("?favorite=maybe", "favorite", TRASH_URL)
        self.assertRefused("?vault=nope", "vault", TRASH_URL)

    def test_the_trash_is_narrowed_by_the_day_entries_were_deleted(self):
        old, recent = self._entry(trashed=True), self._entry(trashed=True)
        VaultEntry.objects.filter(pk=old.pk).update(
            deleted_at=datetime(2026, 3, 10, 23, 30, tzinfo=UTC)
        )
        VaultEntry.objects.filter(pk=recent.pk).update(
            deleted_at=datetime(2026, 3, 20, 12, tzinfo=UTC)
        )
        # Both bounds are inclusive.
        before, after = "?deleted_at_before=", "?deleted_at_after="
        self.assertEqual(self.listed(f"{before}2026-03-09", TRASH_URL), [])
        self.assertEqual(self.listed(f"{before}2026-03-10", TRASH_URL), self.uuids(old))
        self.assertEqual(
            self.listed(f"{after}2026-03-20", TRASH_URL), self.uuids(recent)
        )
        # The day is the caller's: 23:30 UTC is already the 11th in Paris.
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        self.assertEqual(self.listed(f"{before}2026-03-10", TRASH_URL), [])
        counted = self.client.get(f"{TRASH_URL}{before}2026-03-11&limit=1&count=true")
        self.assertEqual(counted["X-Total-Count"], "1")
        self.assertRefused(f"{before}soon", "deleted_at", TRASH_URL)

    def test_a_vault_out_of_reach_lists_like_one_that_does_not_exist(self):
        mine = self._entry(trashed=True)
        self._entry(self.other_vault, trashed=True)
        self.assertEqual(self.listed(url=TRASH_URL), self.uuids(mine))
        hidden = self.client.get(f"{TRASH_URL}?vault={self.other_vault.uuid}")
        absent = self.client.get(f"{TRASH_URL}?vault={uuid.uuid4()}")
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_member_lists_the_trash_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        theirs = self._entry(self.other_vault, trashed=True)
        self.assertEqual(self.listed(url=TRASH_URL), self.uuids(theirs))

    def test_the_trash_is_paged_like_the_list(self):
        entries = [self._entry(trashed=True) for _ in range(51)]
        first = self.client.get(TRASH_URL)
        self.assertEqual(len(first.json()), 50)
        self.assertEqual(first["X-Has-More"], "true")
        page = self.client.get(f"{TRASH_URL}?limit=1&offset=50")
        self.assertEqual([row["uuid"] for row in page.json()], self.uuids(entries[0]))
        self.assertEqual(page["X-Has-More"], "false")
        self.assertRefused("?limit=1001", "limit", TRASH_URL)

    def test_the_trash_is_never_cached(self):
        self.assertIn("no-store", self.client.get(TRASH_URL)["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        self.assertIn(self.client.get(TRASH_URL).status_code, (302, 401, 403))
