"""GitHub as a project's push identity: every read and write the coding graph makes there.

Each call runs `gh` with the push identity's token in that one subprocess's
environment (GH_TOKEN, core/git/identity.py), read from AOC_BOT_TOKEN_FILE or
github_bot_token, so the human's own `gh` login is never used.
A call that fails raises GitHubError: nothing here reports a success, or a PR
as open, that GitHub didn't confirm. (core/git/ops.get_pull_request_status
answers OPEN when it can't tell, which is why the graph doesn't use it.)

Answers are reduced to the shapes in schemas.py, so a test's fake client only
has to produce those. `DryRunGitHub` wraps a client for
`coding_tick.py --dry-run`: it reads through it, and records the writes
instead of making them.
"""
import json
from typing import Any, Dict, List
from urllib.parse import quote

from core.git import ops as git_ops
from core.git.identity import PushIdentity, load_push_identity, subprocess_env
from graphs.coding.schemas import CheckRun, PullRequest, Review

TIMEOUT_S = 30.0
# What `gh pr list` and `gh pr view` read of each PR.
PR_FIELDS = ("number,title,url,state,author,headRefName,headRefOid,body,isDraft,"
             "closingIssuesReferences,mergeCommit,mergedBy")
STATES = ("OPEN", "CLOSED", "MERGED")
# What a dry run's merge returns, in place of a merge commit.
DRY_RUN_SHA = "dry-run"


class GitHubError(Exception):
    """A gh call that failed, with what GitHub said."""


def _login(user: Any) -> str:
    return str((user or {}).get("login") or "")


def _closing_issues(item: Dict[str, Any], repo: str) -> List[int]:
    """The issues a PR closes in its own repository: a reference elsewhere names another repo's number."""
    issues = []
    for ref in item.get("closingIssuesReferences") or []:
        where = ref.get("repository") or {}
        owner, name = _login(where.get("owner")), where.get("name")
        if owner and name and f"{owner}/{name}".lower() != repo.lower():
            continue
        if ref.get("number"):
            issues.append(int(ref["number"]))
    return issues


def _pull_request(item: Any, repo: str) -> PullRequest:
    state = str(item.get("state") or "").upper() if isinstance(item, dict) else ""
    if state not in STATES:
        raise GitHubError(f"GitHub's answer about a PR in {repo} names no state: {str(item)[:200]}")
    return PullRequest(
        number=int(item["number"]), title=item.get("title") or "", url=item.get("url") or "", state=state,
        author=_login(item.get("author")), branch=item.get("headRefName") or "",
        head_sha=item.get("headRefOid") or "", body=item.get("body") or "", draft=bool(item.get("isDraft")),
        issues=_closing_issues(item, repo), merged_sha=(item.get("mergeCommit") or {}).get("oid") or "",
        merged_by=_login(item.get("mergedBy")),
    )


class GitHub:
    """`gh` as one push identity."""

    def __init__(self, identity: PushIdentity):
        self.identity = identity

    async def _gh(self, what: str, *args: str) -> str:
        code, out, err = await git_ops.run_cmd_async(["gh", *args], cwd=".", timeout=TIMEOUT_S,
                                                     env=subprocess_env(self.identity) or None)
        if code != 0:
            raise GitHubError(f"{what} failed: {(err or out).strip()[:300] or f'gh exited {code}'}")
        return out

    async def _json(self, what: str, *args: str) -> Any:
        out = await self._gh(what, *args)
        try:
            return json.loads(out or "null")
        except ValueError as e:
            raise GitHubError(f"{what}: GitHub's answer isn't JSON ({e})")

    # -- reads -----------------------------------------------------------------

    async def open_prs(self, repo: str, author: str) -> List[PullRequest]:
        """The open PRs `author` opened in `repo`. The repository's open PRs (up to 100) are read and
        filtered here: `gh pr list --author` searches, and search can lag behind a merge."""
        items = await self._json(f"listing {repo}'s open PRs", "pr", "list", "--repo", repo, "--state", "open",
                                 "--limit", "100", "--json", PR_FIELDS)
        prs = [_pull_request(item, repo) for item in items or []]
        return [pr for pr in prs if pr["author"].lower() == author.lower()]

    async def pr(self, repo: str, number: int) -> PullRequest:
        return _pull_request(await self._json(f"reading {repo}#{number}", "pr", "view", str(number),
                                              "--repo", repo, "--json", PR_FIELDS), repo)

    async def reviews(self, repo: str, number: int) -> List[Review]:
        items = await self._json(f"reading the reviews of {repo}#{number}",
                                 "api", f"repos/{repo}/pulls/{number}/reviews?per_page=100")
        return [Review(id=int(item.get("id") or 0), login=_login(item.get("user")),
                       state=str(item.get("state") or "").upper(), commit_id=item.get("commit_id") or "")
                for item in items or []]

    async def check_runs(self, repo: str, sha: str) -> List[CheckRun]:
        what = f"reading the checks of {repo}@{sha[:7]}"
        data = await self._json(what, "api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
        if not isinstance(data, dict):
            raise GitHubError(f"{what}: GitHub's answer has no check runs")
        return [CheckRun(id=int(run.get("id") or 0), name=run.get("name") or "", status=run.get("status") or "",
                         conclusion=run.get("conclusion") or "", url=run.get("html_url") or "",
                         app=(run.get("app") or {}).get("slug") or "")
                for run in data.get("check_runs") or []]

    async def issue_labels(self, repo: str, number: int) -> List[str]:
        items = await self._json(f"reading the labels of {repo}#{number}",
                                 "api", f"repos/{repo}/issues/{number}/labels?per_page=100")
        return [str(label.get("name") or "") for label in items or []]

    # -- writes ----------------------------------------------------------------

    async def squash_merge(self, repo: str, number: int, sha: str, title: str) -> str:
        """Squash-merges the PR if its head is still `sha`, and returns the merge commit."""
        what = f"merging {repo}#{number}"
        data = await self._json(what, "api", "-X", "PUT", f"repos/{repo}/pulls/{number}/merge",
                                "-f", "merge_method=squash", "-f", f"sha={sha}",
                                "-f", f"commit_title={title} (#{number})")
        merged = data.get("sha") if isinstance(data, dict) and data.get("merged") else None
        if not merged:
            raise GitHubError(f"{what}: GitHub didn't confirm the merge ({str(data)[:200]})")
        return str(merged)

    async def delete_branch(self, repo: str, branch: str) -> None:
        try:
            await self._gh(f"deleting branch {branch}", "api", "-X", "DELETE",
                           f"repos/{repo}/git/refs/heads/{quote(branch)}")
        except GitHubError as e:
            # Gone already: the repository deletes merged branches itself.
            if "Reference does not exist" not in str(e):
                raise

    async def comment(self, repo: str, number: int, body: str) -> None:
        """Comments on an issue or a PR."""
        await self._gh(f"commenting on {repo}#{number}", "api", "-X", "POST",
                       f"repos/{repo}/issues/{number}/comments", "-f", f"body={body}")

    async def remove_label(self, repo: str, number: int, label: str) -> None:
        await self._gh(f"taking {label} off {repo}#{number}", "api", "-X", "DELETE",
                       f"repos/{repo}/issues/{number}/labels/{quote(label, safe='')}")


def client_for(project: Dict[str, Any]) -> GitHub:
    """A client acting as the project's push identity; PushIdentityError if its token can't be read."""
    return GitHub(load_push_identity(project["push_identity"]))


class DryRunGitHub:
    """Reads through `inner`, and records each write in `writes` instead of making it."""

    def __init__(self, inner: Any):
        self.inner = inner
        self.identity = inner.identity
        self.writes: List[str] = []

    async def open_prs(self, repo: str, author: str) -> List[PullRequest]:
        return await self.inner.open_prs(repo, author)

    async def pr(self, repo: str, number: int) -> PullRequest:
        return await self.inner.pr(repo, number)

    async def reviews(self, repo: str, number: int) -> List[Review]:
        return await self.inner.reviews(repo, number)

    async def check_runs(self, repo: str, sha: str) -> List[CheckRun]:
        return await self.inner.check_runs(repo, sha)

    async def issue_labels(self, repo: str, number: int) -> List[str]:
        return await self.inner.issue_labels(repo, number)

    async def squash_merge(self, repo: str, number: int, sha: str, title: str) -> str:
        self.writes.append(f"squash-merge {repo}#{number} at {sha[:7]}")
        return DRY_RUN_SHA

    async def delete_branch(self, repo: str, branch: str) -> None:
        self.writes.append(f"delete branch {branch} of {repo}")

    async def comment(self, repo: str, number: int, body: str) -> None:
        self.writes.append(f"comment on {repo}#{number}: {body}")

    async def remove_label(self, repo: str, number: int, label: str) -> None:
        self.writes.append(f"take {label} off {repo}#{number}")
