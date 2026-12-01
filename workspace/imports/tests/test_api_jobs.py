import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.imports.models import ImportConnection, ImportJob, ImportJobItem
from workspace.imports.services import jobs as svc
from workspace.people.services.persons import create_person

from .fakes import fake_provider

User = get_user_model()
BASE = "/api/v1/imports"


@override_settings(IMPORTS_ALLOWED_HOSTS=["x", "y"])
class JobsApiTestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="bob", password="pw")
        self.provider = fake_provider()
        self.conn = ImportConnection.objects.create(
            owner=self.user,
            provider="fake",
            name="Cloud",
            base_url="https://x/dav",
            username="a",
        )
        self.theirs = ImportConnection.objects.create(
            owner=self.other,
            provider="fake",
            name="Theirs",
            base_url="https://x/dav",
            username="b",
        )
        self.client.force_authenticate(self.user)
        enqueue_patch = patch("workspace.imports.services.jobs._enqueue")
        self.enqueue = enqueue_patch.start()
        self.addCleanup(enqueue_patch.stop)

    def tearDown(self):
        cache.clear()

    def _create(self, **overrides):
        payload = {
            "connection": str(self.conn.uuid),
            "types": ["files"],
            "options": {"files": {"on_conflict": "skip"}},
        }
        payload.update(overrides)
        return self.client.post(f"{BASE}/jobs", payload, format="json")

    def _job(self, connection=None, **fields):
        fields.setdefault("kinds", ["files"])
        return ImportJob.objects.create(connection=connection or self.conn, **fields)

    def _uuids(self, response):
        return [row["uuid"] for row in response.json()]


class JobCreationTests(JobsApiTestCase):
    def test_create_answers_202_with_the_pending_job(self):
        response = self._create()
        self.assertEqual(response.status_code, 202, response.content)
        data = response.json()
        job = ImportJob.objects.get()
        self.assertEqual(
            data,
            {
                "uuid": str(job.uuid),
                "status": "pending",
                "progress": None,
                "error": "",
                "connection": {"uuid": str(self.conn.uuid), "name": "Cloud"},
                "types": ["files"],
                "options": {
                    "files": {
                        "source_path": "/",
                        "destination": None,
                        "on_conflict": "skip",
                        "create_root_folder": True,
                    },
                    "contacts": None,
                },
                "stats": {"files": None, "contacts": None},
                "cancel_requested_at": None,
                "created_at": data["created_at"],
                "started_at": None,
                "finished_at": None,
            },
        )
        self.assertTrue(data["created_at"].endswith("Z"))
        self.assertEqual(self.client.get(f"{BASE}/jobs/{job.uuid}").json(), data)

    def test_a_connection_of_someone_else_is_refused_like_one_that_does_not_exist(self):
        def refusal(connection):
            response = self._create(connection=str(connection))
            return response.status_code, response.content.replace(
                str(connection).encode(), b"<uuid>"
            )

        absent = refusal(uuid.uuid4())
        self.assertEqual(absent[0], 400)
        self.assertEqual(refusal(self.theirs.uuid), absent)
        self.assertFalse(ImportJob.objects.exists())

    def test_option_errors_are_named_per_type(self):
        response = self._create(options={"files": {"on_conflict": "nope"}})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["options"])
        self.assertEqual(list(response.json()["options"]["files"]), ["on_conflict"])

    def test_a_type_the_server_or_the_provider_does_not_know_is_refused(self):
        self.provider.kinds = frozenset({"files"})
        self.addCleanup(setattr, self.provider, "kinds", type(self.provider).kinds)
        for types in (["photos"], ["contacts"], []):
            with self.subTest(types=types):
                response = self._create(types=types, options={})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["types"])
        self.assertFalse(ImportJob.objects.exists())

    def test_create_is_a_409_while_another_job_runs(self):
        self._job(status=ImportJob.Status.RUNNING)
        response = self._create()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])

    def test_contacts_options_name_the_group_whose_book_takes_them(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        response = self._create(
            types=["contacts"],
            options={
                "contacts": {
                    "books": [
                        {"remote_id": "/contacts"},
                        {"remote_id": "/team", "group": team.pk},
                    ]
                }
            },
        )
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(
            response.json()["options"],
            {
                "files": None,
                "contacts": {
                    "books": [
                        {"remote_id": "/contacts", "group": None},
                        {"remote_id": "/team", "group": team.pk},
                    ]
                },
            },
        )

    def test_a_group_one_is_not_in_is_refused_like_one_that_does_not_exist(self):
        other = Group.objects.create(name="Other")

        def refusal(group_id):
            response = self._create(
                types=["contacts"],
                options={
                    "contacts": {
                        "books": [{"remote_id": "/contacts", "group": group_id}]
                    }
                },
            )
            return response.status_code, response.content.replace(
                str(group_id).encode(), b"<id>"
            )

        absent = refusal(987654)
        self.assertEqual(absent[0], 400)
        self.assertEqual(refusal(other.pk), absent)
        self.assertFalse(ImportJob.objects.exists())

    def test_a_broker_down_still_answers_the_pending_job(self):
        """The job is stored before it is queued: a broker outage leaves it
        pending for the recovery sweep instead of failing the request."""
        self.enqueue.side_effect = ConnectionError("broker down")
        with self.captureOnCommitCallbacks(execute=True):
            response = self._create()
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(ImportJob.objects.get().status, ImportJob.Status.PENDING)

    def test_end_to_end_through_the_api_in_eager_mode(self):
        # Nested patch of the same target overrides setUp's mock for this block.
        with patch(
            "workspace.imports.services.jobs._enqueue",
            side_effect=lambda job: svc.run_job(job.pk),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self._create()
        job = self.client.get(f"{BASE}/jobs/{response.json()['uuid']}").json()
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["progress"], 1.0)
        self.assertEqual(
            job["stats"]["files"],
            {
                "phase": "done",
                "done": 3,
                "total": 3,
                "files": 3,
                "updated": 0,
                "moved": 0,
                "folders": job["stats"]["files"]["folders"],
                "unchanged": 0,
                "skipped": 0,
                "failed": 0,
                "favorites": 0,
                "tags": 0,
                "bytes": job["stats"]["files"]["bytes"],
                "total_bytes": job["stats"]["files"]["total_bytes"],
                "metadata_error": "",
                "root_folder": job["stats"]["files"]["root_folder"],
            },
        )
        self.assertIsNone(job["stats"]["contacts"])
        self.assertTrue(
            File.objects.filter(uuid=job["stats"]["files"]["root_folder"]).exists()
        )


class JobProgressTests(JobsApiTestCase):
    def _progress(self, **fields):
        # Stopped jobs, so that several fit on one connection: a job that
        # ended early keeps the point it reached.
        fields.setdefault("status", ImportJob.Status.CANCELLED)
        job = self._job(**fields)
        return self.client.get(f"{BASE}/jobs/{job.uuid}").json()["progress"]

    def test_progress_is_unknown_until_the_listing_is_over(self):
        self.assertIsNone(self._progress(status=ImportJob.Status.PENDING))
        self.assertIsNone(
            self._progress(
                stats={
                    "files": {"phase": "listing", "total_files": 40, "unchanged": 30}
                },
            )
        )

    def test_progress_is_the_share_of_entries_dealt_with(self):
        stats = {
            "files": {
                "phase": "copying",
                "planned": True,
                "total_files": 8,
                "files": 1,
                "failed": 1,
                # Bookkeeping a slice resumes from: never shown.
                "copy_stack": [["/", "x"]],
            }
        }
        job = self._job(status=ImportJob.Status.RUNNING, stats=stats)
        data = self.client.get(f"{BASE}/jobs/{job.uuid}").json()
        self.assertEqual(data["progress"], 0.25)
        self.assertEqual(data["stats"]["files"]["done"], 2)
        self.assertEqual(data["stats"]["files"]["total"], 8)
        self.assertNotIn("copy_stack", data["stats"]["files"])
        self.assertNotIn("planned", data["stats"]["files"])

    def test_each_type_is_an_equal_share_of_the_job(self):
        stats = {
            "files": {"phase": "done", "planned": True},
            "contacts": {"phase": "listing", "total_cards": 3},
        }
        self.assertEqual(self._progress(kinds=["files", "contacts"], stats=stats), 0.5)
        stats["contacts"] = {
            "phase": "importing",
            "planned": True,
            "total_cards": 4,
            "cards": 1,
        }
        self.assertEqual(
            self._progress(kinds=["files", "contacts"], stats=stats), 0.625
        )

    def test_a_finished_job_is_complete_and_a_failed_one_keeps_its_point(self):
        self.assertEqual(self._progress(status=ImportJob.Status.COMPLETED), 1.0)
        self.assertEqual(
            self._progress(
                status=ImportJob.Status.FAILED,
                stats={
                    "files": {
                        "phase": "copying",
                        "planned": True,
                        "total_files": 4,
                        "files": 1,
                    }
                },
            ),
            0.25,
        )


class JobListTests(JobsApiTestCase):
    def test_the_list_is_a_bare_array_of_ones_own_jobs_newest_first(self):
        first = self._job(status=ImportJob.Status.COMPLETED)
        second = self._job(status=ImportJob.Status.FAILED)
        self._job(self.theirs)
        response = self.client.get(f"{BASE}/jobs")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._uuids(response), [str(second.uuid), str(first.uuid)])
        self.assertEqual(response["X-Has-More"], "false")
        self.assertNotIn("X-Total-Count", response)

    def test_the_list_is_paged_by_limit_and_offset(self):
        first = self._job(status=ImportJob.Status.COMPLETED)
        second = self._job(status=ImportJob.Status.FAILED)
        response = self.client.get(f"{BASE}/jobs", {"limit": 1, "count": "true"})
        self.assertEqual(self._uuids(response), [str(second.uuid)])
        self.assertEqual(response["X-Has-More"], "true")
        self.assertEqual(response["X-Total-Count"], "2")
        response = self.client.get(f"{BASE}/jobs", {"limit": 1, "offset": 1})
        self.assertEqual(self._uuids(response), [str(first.uuid)])
        self.assertEqual(response["X-Has-More"], "false")

    def test_filters(self):
        elsewhere = ImportConnection.objects.create(
            owner=self.user,
            provider="fake",
            name="Élodie's cloud",
            base_url="https://y/dav",
            username="a",
        )
        done = self._job(status=ImportJob.Status.COMPLETED)
        failed = self._job(status=ImportJob.Status.FAILED)
        other = self._job(elsewhere, status=ImportJob.Status.COMPLETED)
        for params, expected in (
            ({"connection": str(elsewhere.uuid)}, [other]),
            (
                {"connection": f"{elsewhere.uuid},{self.conn.uuid}"},
                [other, failed, done],
            ),
            ({"connection_name": "elodie's CLOUD"}, [other]),
            ({"connection_name": "elodie"}, []),
            ({"status": "failed"}, [failed]),
            ({"status": "failed,completed"}, [other, failed, done]),
            ({"ordering": "created_at"}, [done, failed, other]),
            ({"connection": str(self.theirs.uuid)}, []),
        ):
            with self.subTest(params=params):
                response = self.client.get(f"{BASE}/jobs", params)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(
                    self._uuids(response), [str(job.uuid) for job in expected]
                )

    def test_a_malformed_filter_is_a_400_naming_it(self):
        for name, value in (
            ("connection", "nope"),
            ("status", "nope"),
            ("ordering", "uuid"),
            ("limit", "5000"),
        ):
            with self.subTest(name=name):
                response = self.client.get(f"{BASE}/jobs", {name: value})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [name])

    def test_a_job_of_someone_else_answers_like_one_that_does_not_exist(self):
        theirs = self._job(self.theirs)
        absent = uuid.uuid4()
        for method, suffix in (
            ("get", ""),
            ("get", "/items"),
            ("post", "/cancel"),
            ("post", "/retry"),
        ):
            with self.subTest(method=method, suffix=suffix):
                send = getattr(self.client, method)
                answer = send(f"{BASE}/jobs/{theirs.uuid}{suffix}")
                missing = send(f"{BASE}/jobs/{absent}{suffix}")
                self.assertEqual(answer.status_code, 404)
                self.assertTrue(answer.content)
                self.assertEqual(
                    (answer.status_code, answer.content),
                    (missing.status_code, missing.content),
                )
        theirs.refresh_from_db()
        self.assertIsNone(theirs.cancel_requested_at)


class JobItemsTests(JobsApiTestCase):
    def setUp(self):
        super().setUp()
        self.job = self._job(
            kinds=["files", "contacts"], status=ImportJob.Status.COMPLETED
        )
        self.folder = File.objects.create(
            owner=self.user, name="Imported", node_type=File.NodeType.FOLDER
        )
        self.person = create_person(owner=self.user, display_name="Ada")
        self.items = [
            ImportJobItem.objects.create(
                job=self.job,
                kind="files",
                remote_id="/ok",
                status=ImportJobItem.Status.DONE,
                target_uuid=self.folder.uuid,
            ),
            ImportJobItem.objects.create(
                job=self.job,
                kind="files",
                remote_id="/bad",
                status=ImportJobItem.Status.FAILED,
                error="gone",
            ),
            ImportJobItem.objects.create(
                job=self.job,
                kind="contacts",
                remote_id="/contacts/ada.vcf",
                status=ImportJobItem.Status.DONE,
                target_uuid=self.person.uuid,
            ),
            ImportJobItem.objects.create(
                job=self.job,
                kind="contacts",
                remote_id="/contacts/skipped.vcf",
                status=ImportJobItem.Status.SKIPPED,
            ),
        ]
        self.url = f"{BASE}/jobs/{self.job.uuid}/items"

    def _ids(self, response):
        return [row["remote_id"] for row in response.json()]

    def test_an_item_links_the_local_object_it_became(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        rows = response.json()
        self.assertEqual(
            rows[0],
            {
                "uuid": str(self.items[0].uuid),
                "type": "files",
                "remote_id": "/ok",
                "remote_path": "/ok",
                "status": "done",
                "target": str(self.folder.uuid),
                "target_url": f"/api/v1/files/{self.folder.uuid}",
                "error": "",
                "created_at": rows[0]["created_at"],
            },
        )
        self.assertEqual(rows[1]["target"], None)
        self.assertEqual(rows[1]["target_url"], None)
        self.assertEqual(rows[1]["error"], "gone")
        self.assertEqual(rows[2]["target_url"], f"/api/v1/people/{self.person.uuid}")
        # The links are the ones the API serves.
        for row in (rows[0], rows[2]):
            self.assertEqual(self.client.get(row["target_url"]).status_code, 200)

    def test_an_item_reads_as_the_path_it_was_at(self):
        """An entry identified by an id that survives renames still reads as
        the path it was at, the one people know it by."""
        ImportJobItem.objects.filter(pk=self.items[1].pk).update(
            remote_id="42", remote_path="/Docs/a.pdf"
        )
        response = self.client.get(self.url, {"status": "failed"})
        self.assertEqual(
            [(row["remote_id"], row["remote_path"]) for row in response.json()],
            [("42", "/Docs/a.pdf")],
        )

    def test_items_are_filtered_and_paged(self):
        for params, expected in (
            ({"status": "failed"}, ["/bad"]),
            ({"status": "failed,skipped"}, ["/bad", "/contacts/skipped.vcf"]),
            ({"type": "contacts"}, ["/contacts/ada.vcf", "/contacts/skipped.vcf"]),
            ({"type": "contacts", "status": "done"}, ["/contacts/ada.vcf"]),
            ({"limit": 2, "offset": 2}, ["/contacts/ada.vcf", "/contacts/skipped.vcf"]),
        ):
            with self.subTest(params=params):
                response = self.client.get(self.url, params)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self._ids(response), expected)
        response = self.client.get(self.url, {"limit": 1, "count": "true"})
        self.assertEqual(response["X-Has-More"], "true")
        self.assertEqual(response["X-Total-Count"], "4")

    def test_a_malformed_filter_is_a_400_naming_it(self):
        for name in ("status", "type"):
            with self.subTest(name=name):
                response = self.client.get(self.url, {name: "nope"})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [name])


class JobActionsTests(JobsApiTestCase):
    def test_cancel_answers_the_job_and_a_finished_one_refuses(self):
        job = self._job()
        response = self.client.post(f"{BASE}/jobs/{job.uuid}/cancel")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uuid"], str(job.uuid))
        self.assertEqual(response.json()["status"], "cancelled")
        response = self.client.post(f"{BASE}/jobs/{job.uuid}/cancel")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])

    def test_retry_answers_202_with_the_new_job(self):
        failed = self._job(status=ImportJob.Status.FAILED, options={"files": {}})
        response = self.client.post(f"{BASE}/jobs/{failed.uuid}/retry")
        self.assertEqual(response.status_code, 202, response.content)
        self.assertNotEqual(response.json()["uuid"], str(failed.uuid))
        self.assertEqual(response.json()["status"], "pending")
        # The new job holds the connection: a second retry waits for it.
        response = self.client.post(f"{BASE}/jobs/{failed.uuid}/retry")
        self.assertEqual(response.status_code, 409)

    def test_only_a_failed_or_cancelled_job_is_retried(self):
        done = self._job(status=ImportJob.Status.COMPLETED)
        response = self.client.post(f"{BASE}/jobs/{done.uuid}/retry")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(ImportJob.objects.count(), 1)
