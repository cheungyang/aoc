"""The GitHub client: `gh` as the push identity, answers reduced to schemas.py's shapes,
and an error for every failed call, never a guess.

No test reaches GitHub: `run_cmd_async`, which runs `gh`, answers from a script.
"""
import json
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from core.git import ops as git_ops
from core.git.identity import PushIdentity
from graphs.coding.utils.github import DRY_RUN_SHA, DryRunGitHub, GitHub, GitHubError, client_for
from tests.graphs.coding.fakes import SLUG, FakeGitHub

TOKEN = "token-for-tests"


def _gh_pr(number=6, author="aoc-bot", state="OPEN", **fields):
    item = {"number": number, "title": "Show progress", "url": f"https://github.com/{SLUG}/pull/{number}",
            "state": state, "author": {"login": author}, "headRefName": f"agent/{number}-show-progress",
            "headRefOid": "a" * 40, "body": "Closes #5", "isDraft": False, "mergeCommit": None, "mergedBy": None,
            "closingIssuesReferences": [
                {"number": 5, "repository": {"name": "french-learning-cards", "owner": {"login": "cheungyang"}}},
                {"number": 9, "repository": {"name": "elsewhere", "owner": {"login": "cheungyang"}}},
            ]}
    item.update(fields)
    return item


class GhCase(unittest.IsolatedAsyncioTestCase):
    """`gh` answers in turn from `self.answers`: (exit code, stdout, stderr)."""

    def setUp(self):
        self.calls = []
        self.answers = []

        async def run(cmd, cwd, timeout=60.0, env=None):
            self.calls.append({"cmd": cmd, "env": env})
            return self.answers.pop(0)

        patcher = patch.object(git_ops, "run_cmd_async", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = GitHub(PushIdentity(login="aoc-bot", email="aoc-bot@users.noreply.github.com", token=TOKEN))

    def answer(self, data=None, code=0, err=""):
        self.answers.append((code, json.dumps(data) if data is not None else "", err))

    def cmd(self, index=-1):
        return self.calls[index]["cmd"]


class TestReads(GhCase):

    async def test_open_prs_are_the_push_identitys_read_from_the_list_not_from_search(self):
        self.answer([_gh_pr(6), _gh_pr(7, author="AOC-BOT"), _gh_pr(8, author="someone")])

        prs = await self.client.open_prs(SLUG, "aoc-bot")

        self.assertEqual([pr["number"] for pr in prs], [6, 7])
        self.assertEqual(self.cmd()[:7], ["gh", "pr", "list", "--repo", SLUG, "--state", "open"])
        self.assertNotIn("--author", self.cmd())
        self.assertEqual(prs[0], {
            "number": 6, "title": "Show progress", "url": f"https://github.com/{SLUG}/pull/6", "state": "OPEN",
            "author": "aoc-bot", "branch": "agent/6-show-progress", "head_sha": "a" * 40, "body": "Closes #5",
            "draft": False, "issues": [5], "merged_sha": "", "merged_by": "",
        })

    async def test_every_call_carries_the_push_identitys_token_and_only_in_its_environment(self):
        self.answer([])

        await self.client.open_prs(SLUG, "aoc-bot")

        self.assertEqual(self.calls[0]["env"], {"GH_TOKEN": TOKEN})
        self.assertNotIn(TOKEN, " ".join(self.cmd()))

    async def test_a_merged_pr_names_its_merge_commit_and_who_merged_it(self):
        self.answer(_gh_pr(state="MERGED", mergeCommit={"oid": "e" * 40}, mergedBy={"login": "cheungyang"}))

        pr = await self.client.pr(SLUG, 6)

        self.assertEqual((pr["state"], pr["merged_sha"], pr["merged_by"]), ("MERGED", "e" * 40, "cheungyang"))
        self.assertEqual(self.cmd()[:6], ["gh", "pr", "view", "6", "--repo", SLUG])

    async def test_a_failed_lookup_raises_instead_of_answering_open(self):
        self.answer(code=1, err="gh: Could not resolve to a PullRequest (HTTP 502)")

        with self.assertRaises(GitHubError) as raised:
            await self.client.pr(SLUG, 6)

        self.assertIn("HTTP 502", str(raised.exception))
        self.assertIn(f"reading {SLUG}#6", str(raised.exception))

    async def test_an_answer_that_names_no_state_raises(self):
        self.answer({"number": 6})

        with self.assertRaises(GitHubError):
            await self.client.pr(SLUG, 6)

    async def test_an_answer_that_isnt_json_raises(self):
        self.answers.append((0, "<html>", ""))

        with self.assertRaises(GitHubError):
            await self.client.open_prs(SLUG, "aoc-bot")

    async def test_reviews_say_who_what_and_of_which_commit(self):
        self.answer([{"id": 11, "user": {"login": "cheungyang"}, "state": "APPROVED", "commit_id": "a" * 40,
                      "body": "", "submitted_at": "2026-11-18T10:00:00Z"},
                     {"id": 12, "user": None, "state": "commented", "commit_id": "a" * 40}])

        reviews = await self.client.reviews(SLUG, 6)

        self.assertEqual(reviews, [{"id": 11, "login": "cheungyang", "state": "APPROVED", "commit_id": "a" * 40},
                                   {"id": 12, "login": "", "state": "COMMENTED", "commit_id": "a" * 40}])
        self.assertEqual(self.cmd()[1:3], ["api", f"repos/{SLUG}/pulls/6/reviews?per_page=100"])

    async def test_check_runs_of_a_commit(self):
        self.answer({"total_count": 1, "check_runs": [
            {"id": 3, "name": "check", "status": "completed", "conclusion": "success",
             "html_url": "https://github.com/o/r/actions/runs/1/job/3", "app": {"slug": "github-actions"}}]})

        runs = await self.client.check_runs(SLUG, "a" * 40)

        self.assertEqual(runs, [{"id": 3, "name": "check", "status": "completed", "conclusion": "success",
                                 "url": "https://github.com/o/r/actions/runs/1/job/3", "app": "github-actions"}])
        self.assertEqual(self.cmd()[2], f"repos/{SLUG}/commits/{'a' * 40}/check-runs?per_page=100")

    async def test_check_runs_that_arent_check_runs_raise(self):
        self.answer([])

        with self.assertRaises(GitHubError):
            await self.client.check_runs(SLUG, "a" * 40)

    async def test_issue_labels(self):
        self.answer([{"name": "agent:ready"}, {"name": "agent:working"}])

        self.assertEqual(await self.client.issue_labels(SLUG, 5), ["agent:ready", "agent:working"])


class TestWrites(GhCase):

    async def test_a_squash_merge_holds_github_to_the_head_that_was_approved(self):
        self.answer({"sha": "f" * 40, "merged": True, "message": "Pull Request successfully merged"})

        merged = await self.client.squash_merge(SLUG, 6, "a" * 40, "Show progress")

        self.assertEqual(merged, "f" * 40)
        self.assertEqual(self.cmd(), ["gh", "api", "-X", "PUT", f"repos/{SLUG}/pulls/6/merge",
                                      "-f", "merge_method=squash", "-f", f"sha={'a' * 40}",
                                      "-f", "commit_title=Show progress (#6)"])

    async def test_a_merge_github_refuses_raises(self):
        self.answer(code=1, err="gh: Head branch was modified. Review and try the merge again. (HTTP 409)")

        with self.assertRaises(GitHubError) as raised:
            await self.client.squash_merge(SLUG, 6, "a" * 40, "Show progress")

        self.assertIn("HTTP 409", str(raised.exception))

    async def test_a_merge_github_doesnt_confirm_raises(self):
        self.answer({"merged": False, "message": "not mergeable"})

        with self.assertRaises(GitHubError):
            await self.client.squash_merge(SLUG, 6, "a" * 40, "Show progress")

    async def test_deleting_a_branch_that_is_gone_already_is_fine(self):
        self.answer(code=1, err="gh: Reference does not exist (HTTP 422)")

        await self.client.delete_branch(SLUG, "agent/6-show-progress")

        self.assertEqual(self.cmd()[2:5], ["-X", "DELETE", f"repos/{SLUG}/git/refs/heads/agent/6-show-progress"])

    async def test_a_branch_that_cant_be_deleted_raises(self):
        self.answer(code=1, err="gh: Resource not accessible by integration (HTTP 403)")

        with self.assertRaises(GitHubError):
            await self.client.delete_branch(SLUG, "agent/6-show-progress")

    async def test_a_comment_goes_to_the_issue_or_pr(self):
        self.answer({"id": 1})

        await self.client.comment(SLUG, 6, "Deployed abc1234: https://example.com/")

        self.assertEqual(self.cmd()[2:], ["-X", "POST", f"repos/{SLUG}/issues/6/comments",
                                          "-f", "body=Deployed abc1234: https://example.com/"])

    async def test_a_label_comes_off_by_its_quoted_name(self):
        self.answer([])

        await self.client.remove_label(SLUG, 5, "agent:working")

        self.assertEqual(self.cmd()[-1], f"repos/{SLUG}/issues/5/labels/agent%3Aworking")


class TestClientFor(unittest.TestCase):

    def test_it_acts_as_the_projects_push_identity_with_the_bot_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "github_bot_token")
            with open(path, "w", encoding="utf-8") as f:
                f.write(TOKEN + "\n")
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            with patch.dict(os.environ, {"AOC_BOT_TOKEN_FILE": path}):
                client = client_for({"push_identity": "aoc-bot"})

        self.assertEqual((client.identity.login, client.identity.token), ("aoc-bot", TOKEN))


class TestDryRun(unittest.IsolatedAsyncioTestCase):

    async def test_reads_go_through_and_writes_are_only_recorded(self):
        inner = FakeGitHub()
        inner.add_pr(6)
        inner.labels_of[5] = ["agent:working"]
        github = DryRunGitHub(inner)

        self.assertEqual([pr["number"] for pr in await github.open_prs(SLUG, "aoc-bot")], [6])
        self.assertEqual(await github.issue_labels(SLUG, 5), ["agent:working"])
        self.assertEqual(await github.reviews(SLUG, 6), [])
        self.assertEqual(await github.check_runs(SLUG, "a" * 40), [])
        self.assertEqual((await github.pr(SLUG, 6))["number"], 6)

        self.assertEqual(await github.squash_merge(SLUG, 6, "a" * 40, "Show progress"), DRY_RUN_SHA)
        await github.delete_branch(SLUG, "agent/6-show-progress")
        await github.comment(SLUG, 6, "Deployed")
        await github.remove_label(SLUG, 5, "agent:working")

        self.assertEqual(inner.writes, [])
        self.assertEqual(github.writes, [
            f"squash-merge {SLUG}#6 at aaaaaaa", f"delete branch agent/6-show-progress of {SLUG}",
            f"comment on {SLUG}#6: Deployed", f"take agent:working off {SLUG}#5",
        ])


if __name__ == "__main__":
    unittest.main()
