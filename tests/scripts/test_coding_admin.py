"""The admin CLI: projects in coding.db, what the ticks recorded, and the pause switch.

Beyond parsing, its job is to keep bad values out of coding.db and to turn
outcomes into exit codes: 0 done, 1 broken, 2 an operator mistake, which is said
without a traceback.
"""
import io
import os
import tempfile
import unittest
from unittest.mock import patch

from core.storage.coding_store import CodingStore
from graphs.coding.utils import host
from scripts import coding_admin as admin

SLUG = "cheungyang/french-learning-cards"


class AdminCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        environ = patch.dict(os.environ, {"CODING_DB_PATH": os.path.join(tmp.name, "coding.db"),
                                          host.PAUSE_FILE_ENV: os.path.join(tmp.name, "coding_tick.paused"),
                                          host.TICK_ENABLED_ENV: "1"})
        environ.start()
        self.addCleanup(environ.stop)
        self.store = CodingStore()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err):
            code = admin.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def add(self, *extra):
        return self.run_cli("project", "add", SLUG, "--approver", "cheungyang", *extra)


class TestProjectAdd(AdminCase):

    def test_a_project_is_added_with_the_defaults(self):
        code, out, _ = self.add()

        self.assertEqual(code, 0)
        self.assertIn(f"added {SLUG}: french-learning-cards, enabled, approver cheungyang, acts as aoc-bot, "
                      "deploy none", out)
        project = self.store.project(SLUG)
        self.assertEqual((project["auto_runs"], project["deploy_backend"], project["check_command"]),
                         (0, "none", "npm ci && npm run check"))

    def test_its_options(self):
        code, _, _ = self.add("--auto-runs", "--deploy", "GitHub_Pages", "--environment", "github-pages",
                              "--check", "make check")

        self.assertEqual(code, 0)
        project = self.store.project(SLUG)
        self.assertEqual((project["auto_runs"], project["deploy_backend"], project["deploy_environment"],
                          project["check_command"]), (1, "github_pages", "github-pages", "make check"))

    def test_a_project_is_added_once(self):
        self.add()

        code, _, err = self.run_cli("project", "add", SLUG, "--approver", "someone")

        self.assertEqual(code, 2)
        self.assertIn("is a project already", err)
        self.assertEqual(self.store.project(SLUG)["approver"], "cheungyang")

    def test_bad_values_are_operator_mistakes(self):
        for argv, said in ((["project", "add", "french-learning-cards", "--approver", "x"], "OWNER/REPO"),
                           (["project", "add", SLUG, "--approver", "x", "--deploy", "netlfy"], "unknown deploy"),
                           (["project", "add", SLUG, "--approver", "x", "--deploy", "github_deployment"],
                            "needs --environment"),
                           (["project", "add", SLUG, "--approver", " "], "can't be empty")):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
                self.assertNotIn("Traceback", err)
        self.assertEqual(self.store.projects(), [])


class TestProjectChanges(AdminCase):

    def setUp(self):
        super().setUp()
        self.add()

    def test_list(self):
        code, out, _ = self.run_cli("project", "list")

        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(f"{SLUG}: french-learning-cards, enabled"))

    def test_set_reads_each_value_as_its_column_needs(self):
        code, _, _ = self.run_cli("project", "set", SLUG, "enabled=off", "auto_runs=on", "max_concurrent_runs=2",
                                  "deploy_backend=github_deployment", "deploy_environment=production",
                                  "approver=someone", "name=Cards", "check_command=npm test")

        self.assertEqual(code, 0)
        project = self.store.project(SLUG)
        self.assertEqual({key: project[key] for key in ("enabled", "auto_runs", "max_concurrent_runs", "deploy_backend",
                                                        "deploy_environment", "approver", "name", "check_command")},
                         {"enabled": 0, "auto_runs": 1, "max_concurrent_runs": 2, "deploy_backend": "github_deployment",
                          "deploy_environment": "production", "approver": "someone", "name": "Cards",
                          "check_command": "npm test"})

    def test_set_refuses_what_it_cannot_store(self):
        for pairs, said in ((["colour=blue"], "KEY=VALUE"), (["enabled"], "KEY=VALUE"),
                            (["enabled=maybe"], "on or off"), (["max_concurrent_runs=0"], "at least 1"),
                            (["deploy_backend=ftp"], "unknown deploy"), (["slug=o/r"], "KEY=VALUE")):
            with self.subTest(pairs=pairs):
                code, _, err = self.run_cli("project", "set", SLUG, *pairs)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
        self.assertEqual(self.store.project(SLUG)["enabled"], 1)

    def test_a_project_that_isnt_there_cannot_be_changed(self):
        code, _, err = self.run_cli("project", "set", "cheungyang/nothing", "enabled=on")

        self.assertEqual(code, 2)
        self.assertIn("there is no project cheungyang/nothing", err)

    def test_disable_and_enable(self):
        self.run_cli("project", "disable", SLUG)
        self.assertEqual(self.store.project(SLUG)["enabled"], 0)

        code, out, _ = self.run_cli("project", "enable", SLUG)

        self.assertEqual(code, 0)
        self.assertIn("enabled", out)
        self.assertEqual(self.store.project(SLUG)["enabled"], 1)


class TestWhatTheTicksRecorded(AdminCase):

    def test_nothing_recorded_yet(self):
        self.assertEqual(self.run_cli("prs")[1], "no PRs recorded yet\n")
        self.assertEqual(self.run_cli("deployments")[1], "no deployments recorded yet\n")

    def test_prs(self):
        self.store.save_pr(SLUG, 6, status="open", ci_state="green", review_state="none", issue=5, origin="mac",
                           title="Show progress", now="2026-11-18T10:00:00Z")
        self.store.save_pr("cheungyang/other", 1)

        code, out, _ = self.run_cli("prs", "--project", SLUG)

        self.assertEqual(code, 0)
        self.assertEqual(out, f'{SLUG}#6  open  ci green  review none  issue #5  mac  "Show progress"  '
                              "(updated 2026-11-18T10:00:00Z)\n")

    def test_deployments(self):
        self.store.add_deployment(SLUG, "c" * 40, pr=6, now="2026-11-18T10:00:00Z")
        self.store.finish_deployment(SLUG, "c" * 40, "deployed", url="https://example.com/site/",
                                     now="2026-11-18T10:03:00Z")

        code, out, _ = self.run_cli("deployments")

        self.assertEqual(code, 0)
        self.assertEqual(out, f"{SLUG}  ccccccc  deployed  PR #6  (merged 2026-11-18T10:00:00Z, finished "
                              "2026-11-18T10:03:00Z)  https://example.com/site/\n")


class TestPauseAndStatus(AdminCase):

    def test_pause_and_resume_this_hosts_ticks(self):
        code, out, _ = self.run_cli("pause")
        self.assertEqual(code, 0)
        self.assertIn("paused", out)
        enabled, reason = host.tick_enabled()
        self.assertFalse(enabled)
        self.assertIn(f"paused by {os.path.basename(admin.__file__)} — ", reason)
        self.assertIn("already paused", self.run_cli("pause")[1])

        self.assertEqual(self.run_cli("resume"), (0, "resumed: the next tick runs as usual\n", ""))
        self.assertTrue(host.tick_enabled()[0])
        self.assertEqual(self.run_cli("resume")[1], "not paused\n")

    def test_status(self):
        self.add()
        self.store.save_pr(SLUG, 6)
        self.store.add_deployment(SLUG, "c" * 40, pr=6)
        self.store.record_error(SLUG, "french-learning-cards: the tick failed: no token")
        self.store.acquire_lock("nas:123", now="2026-01-01T00:00:00Z")

        code, out, _ = self.run_cli("status")

        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "ticking: on",
            "lock: held by nas:123 until 2026-01-01T00:10:00Z (expired)",
            f"{SLUG}: enabled, 1 open PR(s), 1 pending deployment(s)",
            "  last error: french-learning-cards: the tick failed: no token",
        ])

    def test_status_says_why_ticking_is_off(self):
        switch = host.TICK_ENABLED_ENV
        self.run_cli("pause")
        with patch.dict(os.environ, {switch: "0"}):
            off = self.run_cli("status")[1].splitlines()

        self.assertEqual(off[:2], [f"ticking: off. {switch} is off on this host.", "lock: free"])
        self.assertIn("no projects yet", off[2])


class TestFailures(AdminCase):

    def test_an_unexpected_failure_exits_one_and_says_why(self):
        with patch.object(CodingStore, "projects", side_effect=OSError("disk gone")):
            code, _, err = self.run_cli("project", "list")

        self.assertEqual(code, 1)
        self.assertIn("disk gone", err)


if __name__ == "__main__":
    unittest.main()
