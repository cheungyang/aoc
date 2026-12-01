"""Shared scaffolding for the coding graph's tests: GitHub in memory, a deployer that
answers what it's told, and a coding.db of the test's own.

No test here reaches GitHub or runs `gh`: the graph takes its client from the
state, or from the scheduler's `client_for`, which the tick's tests patch.
"""
import os
import tempfile
import unittest
from typing import Any, Dict, List, Optional

from core.storage.coding_store import CodingStore
from graphs.coding.utils.deploy import DeployStatus
from graphs.coding.utils.github import GitHubError

SLUG = "cheungyang/french-learning-cards"
APPROVER = "cheungyang"
BOT = "aoc-bot"


def sha(n: int) -> str:
    """A commit id that reads as the n-th commit."""
    return f"{n:07d}" + "a" * 33


class FakeGitHub:
    """GitHub as utils/github.py's client presents it, in memory.

    PRs, reviews, check runs and issue labels are set up with the helpers;
    every write is recorded in `writes`, as (method, *args). `fail` maps a
    method name to the GitHubError it raises instead.
    """

    def __init__(self):
        self.identity = None
        self.prs: Dict[int, Dict[str, Any]] = {}
        self.reviews_of: Dict[int, List[Dict[str, Any]]] = {}
        self.runs_of: Dict[str, List[Dict[str, Any]]] = {}
        self.labels_of: Dict[int, List[str]] = {}
        self.writes: List[tuple] = []
        self.fail: Dict[str, GitHubError] = {}
        self._ids = 0
        self.merge_commit = "f" * 40

    def _next_id(self) -> int:
        self._ids += 1
        return self._ids

    def _check(self, method: str) -> None:
        if method in self.fail:
            raise self.fail[method]

    # -- setting it up ---------------------------------------------------------

    def add_pr(self, number: int, title: str = "Show progress through the deck", head: Optional[str] = None,
               author: str = BOT, draft: bool = False, issues=(5,), branch: Optional[str] = None,
               state: str = "OPEN") -> Dict[str, Any]:
        self.prs[number] = {
            "number": number, "title": title, "url": f"https://github.com/{SLUG}/pull/{number}", "state": state,
            "author": author, "branch": branch if branch is not None else f"agent/{number}-show-progress",
            "head_sha": head or sha(number), "body": "", "draft": draft, "issues": list(issues),
            "merged_sha": "", "merged_by": "",
        }
        return self.prs[number]

    def review(self, number: int, state: str = "APPROVED", login: str = APPROVER,
               commit: Optional[str] = None) -> Dict[str, Any]:
        review = {"id": self._next_id(), "login": login, "state": state,
                  "commit_id": commit or self.prs[number]["head_sha"]}
        self.reviews_of.setdefault(number, []).append(review)
        return review

    def check(self, commit: str, conclusion: str = "success", status: str = "completed",
              name: str = "check", app: str = "github-actions") -> Dict[str, Any]:
        run = {"id": self._next_id(), "name": name, "status": status,
               "conclusion": conclusion if status == "completed" else "",
               "url": f"https://github.com/{SLUG}/actions/runs/{self._ids}", "app": app}
        self.runs_of.setdefault(commit, []).append(run)
        return run

    def push(self, number: int, head: str) -> None:
        """A new commit on the PR's branch."""
        self.prs[number]["head_sha"] = head

    def merge_by(self, number: int, login: str = APPROVER, commit: str = "e" * 40) -> None:
        """Someone merges the PR on GitHub."""
        self.prs[number].update(state="MERGED", merged_sha=commit, merged_by=login)

    def written(self, method: str) -> List[tuple]:
        return [write for write in self.writes if write[0] == method]

    # -- the client ------------------------------------------------------------

    async def open_prs(self, repo: str, author: str) -> List[Dict[str, Any]]:
        self._check("open_prs")
        return [dict(pr) for pr in self.prs.values()
                if pr["state"] == "OPEN" and pr["author"].lower() == author.lower()]

    async def pr(self, repo: str, number: int) -> Dict[str, Any]:
        self._check("pr")
        return dict(self.prs[number])

    async def reviews(self, repo: str, number: int) -> List[Dict[str, Any]]:
        self._check("reviews")
        return list(self.reviews_of.get(number, []))

    async def check_runs(self, repo: str, commit: str) -> List[Dict[str, Any]]:
        self._check("check_runs")
        return list(self.runs_of.get(commit, []))

    async def issue_labels(self, repo: str, number: int) -> List[str]:
        self._check("issue_labels")
        return list(self.labels_of.get(number, []))

    async def squash_merge(self, repo: str, number: int, commit: str, title: str) -> str:
        self._check("squash_merge")
        self.writes.append(("squash_merge", number, commit))
        self.prs[number].update(state="MERGED", merged_sha=self.merge_commit, merged_by=BOT)
        return self.merge_commit

    async def delete_branch(self, repo: str, branch: str) -> None:
        self._check("delete_branch")
        self.writes.append(("delete_branch", branch))

    async def comment(self, repo: str, number: int, body: str) -> None:
        self._check("comment")
        self.writes.append(("comment", number, body))

    async def remove_label(self, repo: str, number: int, label: str) -> None:
        self._check("remove_label")
        self.writes.append(("remove_label", number, label))
        self.labels_of[number].remove(label)


class FakeDeployer:
    """A deployer that gives the answer it's told, and keeps the targets it was asked about."""
    name = "github_pages"

    def __init__(self, status: Optional[DeployStatus] = None):
        self.status = status or DeployStatus("pending", detail="building")
        self.targets = []

    async def advance(self, target):
        self.targets.append(target)
        return self.status


class CodingCase(unittest.IsolatedAsyncioTestCase):
    """A coding.db of the test's own, with the French cards project in it, and GitHub in memory."""

    deploy_backend = "github_pages"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = CodingStore(os.path.join(tmp.name, "coding.db"))
        self.store.add_project(SLUG, APPROVER, deploy_backend=self.deploy_backend)
        self.github = FakeGitHub()

    def project(self) -> Dict[str, Any]:
        return self.store.project(SLUG)

    def state(self, **overrides) -> Dict[str, Any]:
        state = {"slug": SLUG, "db_path": self.store.path, "github": self.github, "project": self.project(),
                 "report": []}
        state.update(overrides)
        return state

    def row(self, number: int) -> Dict[str, Any]:
        return self.store.pr(SLUG, number)
