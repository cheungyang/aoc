import os
import sqlite3
import tempfile
import unittest

from core.config.settings import Config
from core.storage import StoreMissing
from core.storage.coding_store import TIME_FORMAT, CodingStore, parse_utc, utc_now

SLUG = "cheungyang/french-learning-cards"


class CodingStoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CodingStore(os.path.join(self._tmp.name, "coding.db"))


class TestTimes(unittest.TestCase):

    def test_times_are_iso_utc_text_that_sorts(self):
        now = utc_now()
        self.assertRegex(now, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(parse_utc(now).strftime(TIME_FORMAT), now)
        self.assertLess("2026-01-01T09:00:00Z", "2026-01-01T10:00:00Z")

    def test_the_default_file_is_the_configured_coding_db(self):
        self.assertEqual(CodingStore().path, Config().coding_db_path)


class TestProjects(CodingStoreCase):

    def test_a_project_is_named_after_its_repository_with_the_defaults(self):
        self.store.add_project(SLUG, "cheungyang", now="2026-11-18T10:00:00Z")

        project = self.store.project(SLUG)

        self.assertEqual(project, {
            "slug": SLUG, "name": "french-learning-cards", "enabled": 1, "auto_runs": 0, "approver": "cheungyang",
            "push_identity": "aoc-bot", "check_command": "npm ci && npm run check", "deploy_backend": "none",
            "deploy_environment": "", "max_concurrent_runs": 1, "last_error": None, "last_error_at": None,
            "created_at": "2026-11-18T10:00:00Z", "updated_at": "2026-11-18T10:00:00Z",
        })

    def test_a_project_is_added_once(self):
        self.store.add_project(SLUG, "cheungyang")

        with self.assertRaises(sqlite3.IntegrityError):
            self.store.add_project(SLUG, "someone")

    def test_settings_change_and_say_when(self):
        self.store.add_project(SLUG, "cheungyang", now="2026-11-18T10:00:00Z")

        self.assertTrue(self.store.update_project(SLUG, deploy_backend="github_pages", now="2026-11-18T11:00:00Z"))
        self.assertFalse(self.store.update_project("cheungyang/nothing", enabled=0))

        project = self.store.project(SLUG)
        self.assertEqual((project["deploy_backend"], project["updated_at"]), ("github_pages", "2026-11-18T11:00:00Z"))

    def test_projects_and_the_enabled_ones(self):
        self.store.add_project("o/b", "x")
        self.store.add_project("o/a", "x", enabled=0)

        self.assertEqual([p["slug"] for p in self.store.projects()], ["o/a", "o/b"])
        self.assertEqual([p["slug"] for p in self.store.projects(enabled_only=True)], ["o/b"])
        self.assertIsNone(self.store.project("o/c"))

    def test_a_failure_is_noted_once_and_cleared_by_a_tick_that_works(self):
        self.store.add_project(SLUG, "cheungyang")

        self.assertTrue(self.store.record_error(SLUG, "no token"))
        self.assertFalse(self.store.record_error(SLUG, "no token"))
        self.assertTrue(self.store.record_error(SLUG, "HTTP 502"))
        self.store.record_error(SLUG, None)
        self.assertIsNone(self.store.project(SLUG)["last_error"])
        self.assertTrue(self.store.record_error(SLUG, "no token"))
        self.assertFalse(self.store.record_error("o/nothing", "no token"))

    def test_a_failure_is_dated_when_it_is_first_noted(self):
        self.store.add_project(SLUG, "cheungyang")

        self.store.record_error(SLUG, "no token", now="2026-11-18T10:00:00Z")
        self.store.record_error(SLUG, "no token", now="2026-11-18T10:05:00Z")
        self.assertEqual(self.store.project(SLUG)["last_error_at"], "2026-11-18T10:00:00Z")

        self.store.record_error(SLUG, None)
        self.assertIsNone(self.store.project(SLUG)["last_error_at"])


class TestPullRequests(CodingStoreCase):

    def test_a_pr_is_added_then_updated_in_place(self):
        self.store.save_pr(SLUG, 6, head_sha="abc", title="Show progress", origin="mac", now="2026-11-18T10:00:00Z")
        self.store.save_pr(SLUG, 6, ci_state="green", now="2026-11-18T10:05:00Z")

        pr = self.store.pr(SLUG, 6)

        self.assertEqual((pr["head_sha"], pr["title"], pr["origin"], pr["ci_state"]), ("abc", "Show progress", "mac",
                                                                                        "green"))
        self.assertEqual((pr["status"], pr["ci_fix_rounds"], pr["review_fix_rounds"], pr["last_reported"]),
                         ("open", 0, 0, ""))
        self.assertEqual(pr["updated_at"], "2026-11-18T10:05:00Z")

    def test_a_new_last_reported_is_dated(self):
        self.store.save_pr(SLUG, 6, last_reported="waiting:abc", now="2026-11-18T10:00:00Z")
        self.store.save_pr(SLUG, 6, ci_state="green", now="2026-11-18T10:05:00Z")

        pr = self.store.pr(SLUG, 6)

        self.assertEqual((pr["reported_at"], pr["updated_at"]), ("2026-11-18T10:00:00Z", "2026-11-18T10:05:00Z"))

    def test_prs_by_project_and_status(self):
        self.store.save_pr(SLUG, 6)
        self.store.save_pr(SLUG, 7, status="merged")
        self.store.save_pr("o/other", 1)

        self.assertEqual([(p["project"], p["number"]) for p in self.store.prs()],
                         [(SLUG, 6), (SLUG, 7), ("o/other", 1)])
        self.assertEqual([p["number"] for p in self.store.prs(SLUG, status="open")], [6])

    def test_only_the_known_statuses_and_origins(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_pr(SLUG, 6, status="lost")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_pr(SLUG, 6, origin="somewhere")


class TestDeployments(CodingStoreCase):

    def test_a_commit_is_asked_for_once(self):
        self.assertTrue(self.store.add_deployment(SLUG, "c" * 40, pr=6, now="2026-11-18T10:00:00Z"))
        self.assertFalse(self.store.add_deployment(SLUG, "c" * 40, pr=6))

        self.assertEqual(self.store.deployments(SLUG), [{
            "project": SLUG, "sha": "c" * 40, "pr": 6, "status": "pending", "url": None,
            "started_at": "2026-11-18T10:00:00Z", "finished_at": None, "detail": None,
        }])

    def test_a_deployment_is_noted_then_settled(self):
        self.store.add_deployment(SLUG, "c" * 40, pr=6)
        self.store.note_deployment(SLUG, "c" * 40, "building")
        self.assertEqual(self.store.deployments(SLUG, status="pending")[0]["detail"], "building")

        self.store.finish_deployment(SLUG, "c" * 40, "deployed", url="https://example.com/", now="2026-11-18T10:02:00Z")

        deployment = self.store.deployments(SLUG)[0]
        self.assertEqual((deployment["status"], deployment["url"], deployment["finished_at"]),
                         ("deployed", "https://example.com/", "2026-11-18T10:02:00Z"))
        self.assertEqual(self.store.deployments(SLUG, status="pending"), [])

    def test_deployments_come_oldest_first(self):
        self.store.add_deployment(SLUG, "b" * 40, now="2026-11-18T11:00:00Z")
        self.store.add_deployment(SLUG, "a" * 40, now="2026-11-18T10:00:00Z")

        self.assertEqual([d["sha"][0] for d in self.store.deployments()], ["a", "b"])


class TestTickLock(CodingStoreCase):

    def test_a_free_lock_is_taken_and_held_against_another_tick(self):
        self.assertTrue(self.store.acquire_lock("nas:1", now="2026-11-18T10:00:00Z"))
        self.assertFalse(self.store.acquire_lock("nas:2", now="2026-11-18T10:05:00Z"))
        self.assertEqual(self.store.lock_holder(), {"id": 1, "owner": "nas:1", "expires_at": "2026-11-18T10:10:00Z"})

    def test_its_owner_extends_it(self):
        self.store.acquire_lock("nas:1", now="2026-11-18T10:00:00Z")

        self.assertTrue(self.store.acquire_lock("nas:1", now="2026-11-18T10:08:00Z"))
        self.assertEqual(self.store.lock_holder()["expires_at"], "2026-11-18T10:18:00Z")

    def test_an_expired_lock_is_free(self):
        self.store.acquire_lock("nas:1", ttl_s=60, now="2026-11-18T10:00:00Z")

        self.assertFalse(self.store.acquire_lock("nas:2", now="2026-11-18T10:00:59Z"))
        self.assertTrue(self.store.acquire_lock("nas:2", now="2026-11-18T10:01:00Z"))
        self.assertEqual(self.store.lock_holder()["owner"], "nas:2")

    def test_only_its_owner_releases_it(self):
        self.store.acquire_lock("nas:1")

        self.assertFalse(self.store.release_lock("nas:2"))
        self.assertTrue(self.store.release_lock("nas:1"))
        self.assertIsNone(self.store.lock_holder())
        self.assertTrue(self.store.acquire_lock("nas:2"))

    def test_the_lock_is_one_row_seen_by_every_connection(self):
        """Two ticks are two processes: each opens its own connection to the file."""
        self.store.acquire_lock("nas:1")

        self.assertFalse(CodingStore(self.store.path).acquire_lock("nas:2"))


class TestCopy(CodingStoreCase):

    def test_a_copy_has_everything_and_writing_it_leaves_the_file_alone(self):
        self.store.add_project(SLUG, "cheungyang")
        self.store.save_pr(SLUG, 6, last_reported="waiting:abc")

        copy = self.store.copy_to(os.path.join(self._tmp.name, "copy.db"))
        copy.save_pr(SLUG, 6, last_reported="red:abc")
        copy.acquire_lock("dry-run")

        self.assertEqual(copy.project(SLUG)["approver"], "cheungyang")
        self.assertEqual(self.store.pr(SLUG, 6)["last_reported"], "waiting:abc")
        self.assertIsNone(self.store.lock_holder())

    def test_there_is_nothing_to_copy_without_the_file(self):
        with self.assertRaises(StoreMissing):
            self.store.copy_to(os.path.join(self._tmp.name, "copy.db"))
        self.assertFalse(self.store.exists())


if __name__ == "__main__":
    unittest.main()
