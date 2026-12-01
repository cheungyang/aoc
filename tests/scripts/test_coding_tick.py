"""The scheduled tick: the lock, the pause switch, one project's failure, and the dry run.

The contract the cron depends on: nothing to do means no output and exit 0, a
tick that can't run means a message on stderr and exit 1, and only one tick
runs at a time. The graph itself is tested in tests/graphs/coding; here it
runs against GitHub in memory (the scheduler's client_for is patched).
"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.git.identity import PushIdentityError
from core.scheduler.script_runner import check_script
from core.storage.coding_store import CodingStore
from graphs.coding.nodes import scheduler
from graphs.coding.utils import host
from scripts import coding_tick as tick
from tests.graphs.coding.fakes import APPROVER, SLUG, FakeGitHub, sha

OTHER = "cheungyang/other-project"


class TickCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environ = patch.dict(os.environ, {"CODING_DB_PATH": os.path.join(self.tmp.name, "coding.db"),
                                          host.PAUSE_FILE_ENV: os.path.join(self.tmp.name, "coding_tick.paused"),
                                          host.TICK_ENABLED_ENV: "1"})
        environ.start()
        self.addCleanup(environ.stop)
        self.store = CodingStore()
        self.github = FakeGitHub()
        self.clients = {}
        client_for = patch.object(scheduler, "client_for", side_effect=self.client_for)
        self.client_for_mock = client_for.start()
        self.addCleanup(client_for.stop)

    def client_for(self, project):
        client = self.clients.get(project["slug"], self.github)
        if isinstance(client, Exception):
            raise client
        return client

    def add_project(self, slug=SLUG, **settings):
        self.store.add_project(slug, APPROVER, **settings)

    def waiting_pr(self, github=None, number=6):
        github = github or self.github
        github.add_pr(number)
        github.check(sha(number))

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tick.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class TestHasWork(TickCase):
    """The scheduler asks this in-process before it starts a tick."""

    def test_the_scheduler_accepts_the_script(self):
        self.assertEqual(check_script(os.path.basename(tick.__file__)), [])

    def test_no_coding_db_means_no_work_and_creates_none(self):
        self.assertFalse(tick.has_work(None)[0])
        self.assertFalse(self.store.exists())

    def test_no_enabled_project_means_no_work(self):
        self.add_project(enabled=0)
        self.assertFalse(tick.has_work(None)[0])

    def test_an_enabled_project_is_work(self):
        self.add_project()
        self.assertEqual(tick.has_work(None), (True, "enabled projects to tick"))

    def test_a_paused_or_switched_off_host_has_no_work(self):
        self.add_project()
        host.pause("by hand")
        work, reason = tick.has_work(None)
        self.assertFalse(work)
        self.assertIn("by hand", reason)
        host.unpause()
        with patch.dict(os.environ, {host.TICK_ENABLED_ENV: "0"}):
            self.assertFalse(tick.has_work(None)[0])

    def test_importing_it_does_not_change_directory(self):
        import importlib.util

        cwd = os.getcwd()
        spec = importlib.util.spec_from_file_location("tick_again", tick.__file__)
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        self.assertEqual(os.getcwd(), cwd)


class TestTicking(TickCase):

    def test_no_projects_is_silent_and_creates_nothing(self):
        self.assertEqual(self.run_main(), (0, "", ""))
        self.assertFalse(self.store.exists())

    def test_what_happened_is_printed_once(self):
        self.add_project()
        self.waiting_pr()

        first, second = self.run_main(), self.run_main()

        self.assertEqual(first, (0, 'french-learning-cards: #6 "Show progress through the deck" is green and waiting '
                                    f'for your review: https://github.com/{SLUG}/pull/6\n', ""))
        self.assertEqual(second, (0, "", ""))

    def test_only_enabled_projects_get_a_tick(self):
        self.add_project()
        self.add_project(OTHER, enabled=0)

        self.run_main()

        self.assertEqual([call.args[0]["slug"] for call in self.client_for_mock.call_args_list], [SLUG])

    def test_project_names_one_of_them(self):
        self.add_project()
        self.add_project(OTHER)

        self.assertEqual(self.run_main("--project", OTHER)[0], 0)
        self.assertEqual([call.args[0]["slug"] for call in self.client_for_mock.call_args_list], [OTHER])

    def test_a_project_that_isnt_an_enabled_one_cannot_run(self):
        self.add_project()

        code, out, err = self.run_main("--project", "cheungyang/nothing")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("cheungyang/nothing isn't an enabled project", err)

    def test_a_coding_db_that_cant_be_read_is_loud(self):
        with open(self.store.path, "w", encoding="utf-8") as f:
            f.write("not a database")

        code, out, err = self.run_main()

        self.assertEqual((code, out), (1, ""))
        self.assertIn("could not run", err)

    def test_only_the_report_reaches_stdout(self):
        self.add_project()
        self.waiting_pr()
        reads = self.github.open_prs

        async def chatty(repo, author):
            print("GraphsLoader: Loaded/Reloaded graph")
            return await reads(repo, author)

        self.github.open_prs = chatty

        code, out, err = self.run_main()

        self.assertTrue(out.startswith("french-learning-cards: #6"))
        self.assertIn("GraphsLoader", err)


class TestOneTickAtATime(TickCase):

    def test_a_tick_finding_the_lock_held_does_nothing_and_says_nothing(self):
        self.add_project()
        self.waiting_pr()
        self.store.acquire_lock("nas:123")

        self.assertEqual(self.run_main(), (0, "", ""))
        self.client_for_mock.assert_not_called()
        self.assertEqual(self.store.lock_holder()["owner"], "nas:123")

    def test_a_lock_left_by_a_dead_tick_expires(self):
        self.add_project()
        self.waiting_pr()
        self.store.acquire_lock("nas:123", now="2026-01-01T00:00:00Z")

        code, out, _ = self.run_main()

        self.assertEqual(code, 0)
        self.assertIn("waiting for your review", out)

    def test_the_lock_is_released_after_the_tick_even_when_a_project_fails(self):
        self.add_project()
        self.clients[SLUG] = RuntimeError("boom")

        self.run_main()

        self.assertIsNone(self.store.lock_holder())

    def test_the_tick_holds_the_lock_while_it_runs(self):
        self.add_project()
        seen = []
        reads = self.github.open_prs

        async def look(repo, author):
            seen.append((self.store.lock_holder()["owner"], CodingStore().acquire_lock("nas:other")))
            return await reads(repo, author)

        self.github.open_prs = look

        self.run_main()

        self.assertEqual(seen, [(tick.lock_owner(), False)])

    def test_a_tick_that_lost_the_lock_leaves_the_other_projects_to_the_next(self):
        self.add_project()
        self.add_project(OTHER)
        reads = self.github.open_prs

        async def taken_over(repo, author):
            self.store.release_lock(tick.lock_owner())
            self.store.acquire_lock("nas:next")
            return await reads(repo, author)

        self.github.open_prs = taken_over

        self.run_main()

        self.assertEqual([call.args[0]["slug"] for call in self.client_for_mock.call_args_list], [SLUG])
        self.assertEqual(self.store.lock_holder()["owner"], "nas:next")


class TestPauseSwitch(TickCase):

    def test_a_paused_host_runs_nothing_and_says_nothing(self):
        self.add_project()
        self.waiting_pr()
        host.pause("by hand")

        self.assertEqual(self.run_main(), (0, "", ""))
        self.client_for_mock.assert_not_called()

    def test_the_environment_switch_stops_it_too(self):
        self.add_project()
        with patch.dict(os.environ, {host.TICK_ENABLED_ENV: "off"}):
            self.assertEqual(self.run_main(), (0, "", ""))
        self.client_for_mock.assert_not_called()


class TestOneProjectFailing(TickCase):

    def test_it_is_reported_once_and_the_projects_after_it_still_tick(self):
        self.add_project()
        self.add_project(OTHER)
        self.clients[SLUG] = PushIdentityError("Machine-user token file not found")
        self.clients[OTHER] = other = FakeGitHub()
        self.waiting_pr(other)

        first, second = self.run_main(), self.run_main()

        self.assertEqual(first[1].splitlines(), [
            "french-learning-cards: the tick failed: Machine-user token file not found",
            'other-project: #6 "Show progress through the deck" is green and waiting for your review: '
            f"https://github.com/{SLUG}/pull/6",
        ])
        self.assertEqual(second, (0, "", ""))
        self.assertIsNone(self.store.lock_holder())

    def test_a_project_that_works_again_is_reported_again_when_it_next_fails(self):
        self.add_project()
        self.clients[SLUG] = RuntimeError("boom")
        self.run_main()
        del self.clients[SLUG]

        self.run_main()
        self.assertIsNone(self.store.project(SLUG)["last_error"])

        self.clients[SLUG] = RuntimeError("boom")
        self.assertIn("the tick failed: boom", self.run_main()[1])


class TestDryRun(TickCase):

    def snapshot(self):
        return self.store.projects(), self.store.prs(), self.store.deployments(), self.store.lock_holder()

    def test_it_says_what_a_tick_would_do_and_writes_nothing(self):
        self.add_project(deploy_backend="github_pages")
        self.github.add_pr(6)
        self.github.check(sha(6))
        self.github.review(6)
        before = self.snapshot()

        code, out, err = self.run_main("--dry-run")

        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), [
            "Dry run: nothing was written to GitHub or coding.db.",
            'french-learning-cards: merged #6 "Show progress through the deck", deploying',
            f"  would squash-merge {SLUG}#6 at {sha(6)[:7]}",
            f"  would delete branch agent/6-show-progress of {SLUG}",
        ])
        self.assertEqual(self.github.writes, [])
        self.assertEqual(self.snapshot(), before)

    def test_it_reports_only_what_a_real_tick_would_report_now(self):
        self.add_project()
        self.waiting_pr()
        self.run_main()

        self.assertEqual(self.run_main("--dry-run"), (0, "", ""))

    def test_it_works_while_paused_and_while_another_tick_holds_the_lock(self):
        self.add_project()
        self.waiting_pr()
        self.store.acquire_lock("nas:123")
        host.pause("by hand")

        code, out, _ = self.run_main("--dry-run")

        self.assertEqual(code, 0)
        self.assertIn("waiting for your review", out)
        self.assertEqual(self.store.lock_holder()["owner"], "nas:123")


class TestInvokedAsTheCronDoes(unittest.TestCase):
    """Executed as a file, the way the script-executor runs it."""

    def test_with_no_projects_it_is_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "CODING_DB_PATH": os.path.join(tmp, "coding.db")}
            result = subprocess.run([sys.executable, tick.__file__], capture_output=True, text=True, env=env)

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
