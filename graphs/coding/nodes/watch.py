"""watch: every open PR the project's push identity opened, and what each one needs.

From GitHub, for each one:
- CI is the `check` run GitHub Actions posted on the PR's head commit, the
  check main's branch protection requires: green, red, pending, or missing.
  A `check` run any other app posts doesn't count.
- Approval is the approver's latest decisive review (APPROVED,
  CHANGES_REQUESTED or DISMISSED) being APPROVED, of the head commit. Nobody
  else's review counts, and neither do labels or comments such as /approve: an
  agent session on the Mac runs under the owner's login, so those can't be
  trusted to come from the owner. An approval of an older commit doesn't count,
  whether or not GitHub dismissed it when the new commit was pushed.

Then:
- approved and green: squash-merge as the push identity, only if the head is
  still the commit that was approved and tested, delete the branch, and ask for
  a deployment of the merge commit when the project deploys. A merge GitHub
  refuses is reported, and the PR stays open;
- red CI, changes requested on the head commit, or green and waiting for a
  review: reported. Fix rounds come in 3b;
- a draft is tracked, and never merged.

A PR the graph tracks that GitHub no longer lists as open was merged by someone
else, which is bookkept like a merge, or closed, which takes agent:working off
the issue it would have closed.

Each state is reported once: `prs.last_reported` keeps the last one said (e.g.
`waiting:<sha>`), and a line is posted only when it changes. A PR whose checks
or reviews can't be read is skipped this tick, and that is said once too.
"""
from typing import Any, Dict, List, Optional, Tuple

from core.storage.coding_store import CodingStore
from graphs.coding.utils.deploy import deploy_configured
from graphs.coding.nodes.deploy import deploy_config
from graphs.coding.schemas import CheckRun, CodingState, Project, PullRequest, Review
from graphs.coding.utils import report
from graphs.coding.utils.github import GitHubError

# The run main's branch protection requires, and the app it requires it from
# (GitHub Actions, app 15368): the only CI that counts. Any GitHub App with
# checks:write can post a run named `check`.
REQUIRED_CHECK = "check"
REQUIRED_APP = "github-actions"
# The reviews that decide; one that only comments leaves the verdict as it was.
DECISIVE = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
WORKING = "agent:working"
# The Mac skill's branches (scripts/coding_task.py). An E2B run's PR has its row before watch sees it.
MAC_BRANCH = "agent/"

Row = Dict[str, Any]


def ci_state(runs: List[CheckRun]) -> Tuple[str, Optional[CheckRun]]:
    """The commit's `check` run from GitHub Actions, the newest if it ran more than once:
    (green, red, pending or missing; the run)."""
    checks = [run for run in runs if run["name"] == REQUIRED_CHECK and run["app"] == REQUIRED_APP]
    if not checks:
        return "missing", None
    run = max(checks, key=lambda r: r["id"])
    if run["status"] != "completed":
        return "pending", run
    return ("green" if run["conclusion"] == "success" else "red"), run


def review_state(reviews: List[Review], approver: str, head_sha: str) -> Tuple[str, Optional[Review]]:
    """The approver's latest decisive review: approved or changes_requested if it's of `head_sha`, else none."""
    theirs = [r for r in reviews if r["login"].lower() == approver.lower() and r["state"] in DECISIVE]
    if not theirs:
        return "none", None
    latest = max(theirs, key=lambda r: r["id"])
    if latest["state"] == "DISMISSED" or latest["commit_id"] != head_sha:
        return "none", latest
    return latest["state"].lower(), latest


def origin_of(branch: str) -> str:
    """Where a PR the graph didn't open came from."""
    return "mac" if branch.startswith(MAC_BRANCH) else "unknown"


def _issue(pr: PullRequest) -> Optional[int]:
    return pr["issues"][0] if pr["issues"] else None


async def watch_node(state: CodingState) -> Dict[str, Any]:
    project, github = state["project"], state["github"]
    store = CodingStore(state.get("db_path") or None)
    listed = await github.open_prs(project["slug"], project["push_identity"])
    lines: List[str] = []
    for pr in listed:
        lines += await _watch(store, project, github, pr)
    still_open = {pr["number"] for pr in listed}
    for row in store.prs(project["slug"], status="open"):
        if row["number"] not in still_open:
            lines += await _settle(store, project, github, row)
    return {"report": lines}


async def _watch(store: CodingStore, project: Project, github: Any, pr: PullRequest) -> List[str]:
    """An open PR: records what GitHub says of it, merges it if it may, and says what changed."""
    head = pr["head_sha"]
    row = store.pr(project["slug"], pr["number"])
    seen: Row = {"branch": pr["branch"], "head_sha": head, "title": pr["title"], "url": pr["url"],
                 "issue": _issue(pr), "status": "open"}
    if row is None:
        seen["origin"] = origin_of(pr["branch"])
    try:
        ci, run = ci_state(await github.check_runs(project["slug"], head))
        review, by = review_state(await github.reviews(project["slug"], pr["number"]), project["approver"], head)
    except GitHubError as e:
        return _say_once(store, project, pr, row, seen, f"unchecked:{head}", report.unchecked(project, pr, e))
    seen.update(ci_state=ci, review_state=review)
    if ci == "green" and review == "approved" and not pr["draft"]:
        return await _merge(store, project, github, pr, row, seen)
    key, line = _news(project, pr, row, ci, run, review, by)
    return _say_once(store, project, pr, row, seen, key, line)


def _news(project: Project, pr: PullRequest, row: Optional[Row], ci: str, run: Optional[CheckRun],
          review: str, by: Optional[Review]) -> Tuple[str, str]:
    """What to say about an open PR that isn't merged, and the key that says it once; ("", "") for nothing."""
    head = pr["head_sha"]
    if pr["draft"]:
        if ci == "green" and review == "approved":
            return f"draft:{head}", report.draft_approved(project, pr)
        return "", ""
    if ci == "red":
        return f"red:{head}", report.red(project, pr, run)
    if review == "changes_requested":
        return f"changes:{by['id']}", report.changes_requested(project, pr, by["login"])
    if ci == "green":
        return f"waiting:{head}", report.waiting(project, pr)
    # No `check` run on a commit pushed a moment ago is normal; still none a tick later is news.
    if ci == "missing" and row and row["head_sha"] == head and row["ci_state"] == "missing":
        return f"missing:{head}", report.missing(project, pr)
    return "", ""


def _say_once(store: CodingStore, project: Project, pr: Row, row: Optional[Row], seen: Row, key: str,
              line: str) -> List[str]:
    """Saves what was seen of the PR; `line` is said only if `key` isn't what was said last."""
    if key and key != (row or {}).get("last_reported"):
        store.save_pr(project["slug"], pr["number"], **seen, last_reported=key)
        return [line]
    store.save_pr(project["slug"], pr["number"], **seen)
    return []


async def _merge(store: CodingStore, project: Project, github: Any, pr: PullRequest, row: Optional[Row],
                 seen: Row) -> List[str]:
    """Squash-merges an approved, green PR at the commit that was approved and tested, and deletes its branch."""
    head = pr["head_sha"]
    try:
        merged_sha = await github.squash_merge(project["slug"], pr["number"], head, pr["title"])
    except GitHubError as e:
        return _say_once(store, project, pr, row, seen, f"merge-failed:{head}", report.merge_failed(project, pr, e))
    lines = [report.merged(project, pr, _record_merge(store, project, pr["number"], merged_sha, seen))]
    if pr["branch"]:
        try:
            await github.delete_branch(project["slug"], pr["branch"])
        except GitHubError as e:
            lines.append(report.branch_kept(project, pr["branch"], e))
    return lines


def _record_merge(store: CodingStore, project: Project, number: int, merged_sha: str, seen: Row) -> bool:
    """Marks the PR merged, and asks for its merge commit to be deployed if the project deploys; True if it asked."""
    store.save_pr(project["slug"], number, **{**seen, "status": "merged", "merged_sha": merged_sha or None})
    return (bool(merged_sha) and deploy_configured(deploy_config(project))
            and store.add_deployment(project["slug"], merged_sha, number))


async def _settle(store: CodingStore, project: Project, github: Any, row: Row) -> List[str]:
    """A PR the graph tracks that GitHub no longer lists as open: merged by someone else, or closed."""
    try:
        pr = await github.pr(project["slug"], row["number"])
        if pr["state"] == "MERGED":
            deploying = _record_merge(store, project, row["number"], pr["merged_sha"], {"title": pr["title"]})
            return [report.merged_elsewhere(project, pr, pr["merged_by"], deploying)]
        if pr["state"] == "CLOSED":
            released = await _release(github, project["slug"], _issue(pr) or row["issue"])
            store.save_pr(project["slug"], row["number"], status="closed")
            return [report.closed(project, pr, released)]
    except GitHubError as e:
        return _say_once(store, project, row, row, {}, f"unchecked:{row['head_sha']}",
                         report.unchecked(project, row, e))
    # Open, but not listed: no longer the push identity's, or past the first 100.
    return []


async def _release(github: Any, slug: str, issue: Optional[int]) -> Optional[int]:
    """Takes agent:working off the issue a closed PR would have closed; the issue, if it had the label."""
    if not issue or WORKING not in await github.issue_labels(slug, issue):
        return None
    await github.remove_label(slug, issue, WORKING)
    return issue
