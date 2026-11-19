"""The Mac coding-task skill's commands (scripts/coding_task.py).

Only what runs without GitHub: the GitHub calls are tried by hand, on a real issue.
"""
import unittest
from unittest import mock

from scripts import coding_task as ct


class TestReferences(unittest.TestCase):

    def test_issue_references(self):
        self.assertEqual(ct.parse_issue_ref("cheungyang/french-learning-cards#12"),
                         ("cheungyang/french-learning-cards", 12))
        self.assertEqual(ct.parse_issue_ref("https://github.com/o/r/issues/3"), ("o/r", 3))
        self.assertEqual(ct.parse_issue_ref("https://github.com/o/r/pull/4/"), ("o/r", 4))
        for bad in ("o/r", "#3", "https://gitlab.com/o/r/issues/3"):
            with self.assertRaises(ct.TaskError):
                ct.parse_issue_ref(bad)

    def test_repository_urls(self):
        for url in ("https://github.com/o/r.git", "https://github.com/o/r", "git@github.com:o/r.git"):
            self.assertEqual(ct.parse_repo_url(url), "o/r")
        with self.assertRaises(ct.TaskError):
            ct.parse_repo_url("https://gitlab.com/o/r.git")

    def test_branch_names(self):
        self.assertEqual(ct.issue_branch(7, "Add a card counter!"), "agent/7-add-a-card-counter")
        self.assertEqual(ct.issue_branch(8, "???"), "agent/8-task")
        self.assertLessEqual(len(ct.slugify("word " * 30)), 40)
        self.assertFalse(ct.slugify("word " * 30).endswith("-"))


class TestCheckStates(unittest.TestCase):

    def test_check_runs(self):
        self.assertEqual(ct.checks_state([]), "none")
        self.assertEqual(ct.checks_state([{"status": "completed", "conclusion": "success"}]), "green")
        self.assertEqual(ct.checks_state([{"status": "in_progress", "conclusion": None}]), "pending")
        self.assertEqual(ct.checks_state([{"status": "completed", "conclusion": "success"},
                                          {"status": "completed", "conclusion": "failure"}]), "red")

    def test_pull_request_rollup(self):
        # `gh pr view --json statusCheckRollup`: check runs in capitals, commit statuses with `state`.
        self.assertEqual(ct.checks_state([{"status": "COMPLETED", "conclusion": "FAILURE"}]), "red")
        self.assertEqual(ct.checks_state([{"context": "ci/x", "state": "ERROR"}]), "red")
        self.assertEqual(ct.checks_state([{"context": "ci/x", "state": "PENDING"}]), "pending")
        self.assertEqual(ct.red_check_names([{"name": "check", "conclusion": "FAILURE"},
                                             {"context": "ci/x", "state": "SUCCESS"}]), ["check"])


class TestShipRules(unittest.TestCase):

    def test_only_bot_commits_pass(self):
        bot = f"abc1234|aoc-bot|{ct.BOT_EMAIL}|aoc-bot|{ct.BOT_EMAIL}"
        human_author = f"def5678|Someone|someone@example.com|aoc-bot|{ct.BOT_EMAIL}"
        human_committer = f"aaa9999|aoc-bot|{ct.BOT_EMAIL}|Someone|someone@example.com"
        self.assertEqual(ct.foreign_commits(bot), [])
        bad = ct.foreign_commits("\n".join([bot, human_author, human_committer, ""]))
        self.assertEqual([line.split()[0] for line in bad], ["def5678", "aaa9999"])

    def test_workflow_changes_are_named(self):
        self.assertEqual(ct.workflow_changes(["src/a.ts", ".github/workflows/ci.yml", ".github/dependabot.yml"]),
                         [".github/workflows/ci.yml"])

    def test_body_closes_its_issue_once(self):
        self.assertTrue(ct.closes_line("Adds X.", 5).rstrip().endswith("Closes #5"))
        self.assertEqual(ct.closes_line("Fixes #5 by doing Y.", 5).count("#5"), 1)
        self.assertIn("Closes #5", ct.closes_line("Mentions #50 only.", 5))


class TestCommandLine(unittest.TestCase):

    def test_node_keeps_the_commands_own_options(self):
        args = ct.parse_args(["node", "npm", "run", "check", "--", "--silent"])
        self.assertEqual(args.command, ["npm", "run", "check", "--", "--silent"])

    def test_ship_needs_one_mode(self):
        with self.assertRaises(SystemExit):
            ct.parse_args(["ship", "clone"])

    def test_gh_token_in_the_environment_is_ignored(self):
        with mock.patch.dict("os.environ", {"GH_TOKEN": "x", "GITHUB_TOKEN": "y"}):
            env = ct.GitHub().env
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("GITHUB_TOKEN", env)


if __name__ == "__main__":
    unittest.main()
