#!/usr/bin/env python3
"""Commands for the Mac coding-task skill: turn an agent:ready issue into a pull request, as aoc-bot.

    scripts/coding_task.py list [--json]
    scripts/coding_task.py claim OWNER/REPO#N
    scripts/coding_task.py release OWNER/REPO#N REASON
    scripts/coding_task.py workspace OWNER/REPO#N
    scripts/coding_task.py workspace OWNER/REPO --pr N
    scripts/coding_task.py ship WORKSPACE --issue N --title TITLE --body-file FILE
    scripts/coding_task.py ship WORKSPACE --pr N [--comment-file FILE]
    scripts/coding_task.py node COMMAND [ARGS...]

The skill that uses them is antigravity/skills/coding-task/SKILL.md.

`list` shows the ready issues (open, labelled agent:ready, not agent:working or
needs:human) in the owner's repositories, the aoc-bot PRs whose CI is red or whose
review asked for changes, and whether each default branch is green. `claim` labels
an issue agent:working; `release` gives it back with needs:human and a reason.
`workspace` prepares ~/aoc-work/<repo> on an agent/ branch: commits there are made
as aoc-bot, and a plain `git push` fails on purpose. `ship` is the only way work
leaves: it refuses commits not made by aoc-bot, workflow edits and anything the
privacy check (scripts/privacy_scan.py) flags, then pushes without force and opens
the PR ("Closes #N") or updates it. `node` runs a command on the Node version in
the current directory's .nvmrc, through fnm.

`gh` must be signed in as aoc-bot, as its active account: every command checks
before it touches GitHub, and git pushes with gh's credential, so every GitHub
write is aoc-bot's.

Exit codes: 0 done, 1 refused or failed, 2 usage error.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bootstrap import ensure_project_interpreter  # noqa: E402
from _bootstrap import project_root as _project_root  # noqa: E402

if __name__ == "__main__":
    ensure_project_interpreter()

if _project_root() not in sys.path:
    sys.path.insert(0, _project_root())

import privacy_scan  # noqa: E402
from core.git import privacy  # noqa: E402

OWNER = os.environ.get("CODING_TASK_OWNER", "cheungyang")
BOT = "aoc-bot"
BOT_EMAIL = f"{BOT}@users.noreply.github.com"
WORK_ROOT = Path(os.environ.get("CODING_TASK_WORK_ROOT", "~/aoc-work")).expanduser()
BRANCH_PREFIX = "agent/"
# A work clone's push URL: a plain `git push` fails on purpose, so work leaves only through `ship`.
NO_PUSH_URL = "no-push://use-coding_task.py-ship"
# git authenticates with gh's active account; the empty value first clears any other helper.
GH_CREDENTIAL = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
SWITCH_HINT = ("make aoc-bot gh's active account: `gh auth login --with-token < ~/aoc/github_bot_token`, "
               "or `gh auth switch -u aoc-bot` if it is already signed in")

READY, WORKING, NEEDS_HUMAN, MAC_ONLY = "agent:ready", "agent:working", "needs:human", "runner:mac"
LABELS = {
    READY: ("0e8a16", "Ready for a coding agent to pick up"),
    WORKING: ("fbca04", "A coding agent has claimed this"),
    NEEDS_HUMAN: ("d93f0b", "A coding agent got stuck: needs a person"),
    MAC_ONLY: ("5319e7", "Only the Mac coding skill takes this, never E2B"),
}
# Check run conclusions and commit status states that make a commit red.
RED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "error"}
WORKFLOWS_DIR = ".github/workflows/"
CLAIM_NOTE = ("🤖 Claimed by a coding session on the Mac, working as aoc-bot. "
              "Its pull request will link back here.")


class TaskError(Exception):
    """A refusal or a failure, worded for the person running the session."""


# --- Pure helpers -------------------------------------------------------------

def parse_issue_ref(ref: str) -> Tuple[str, int]:
    """'owner/repo#12', or a github.com issue or PR URL, -> ('owner/repo', 12)."""
    m = re.fullmatch(r"(?:https://github\.com/)?([\w.-]+/[\w.-]+?)(?:#|/issues/|/pull/)(\d+)/?",
                     ref.strip())
    if not m:
        raise TaskError(f"expected OWNER/REPO#NUMBER or a GitHub issue URL, got {ref!r}")
    return m.group(1), int(m.group(2))


def parse_repo_url(url: str) -> str:
    """'https://github.com/owner/repo(.git)' or 'git@github.com:owner/repo.git' -> 'owner/repo'."""
    m = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?", url.strip())
    if not m:
        raise TaskError(f"origin isn't a GitHub repository: {url!r}")
    return m.group(1)


def slugify(title: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:limit].rstrip("-") or "task"


def issue_branch(number: int, title: str) -> str:
    return f"{BRANCH_PREFIX}{number}-{slugify(title)}"


def repo_dir(slug: str) -> Path:
    return WORK_ROOT / slug.split("/", 1)[1]


def checks_state(runs: Iterable[Dict[str, Any]]) -> str:
    """'red', 'pending', 'green', or 'none', for check runs or PR rollup entries."""
    runs = list(runs)
    if not runs:
        return "none"

    def outcome(run):
        return (run.get("conclusion") or run.get("state") or "").lower()

    if any(outcome(r) in RED for r in runs):
        return "red"
    if any((r.get("status") or "completed").lower() != "completed" or outcome(r) == "pending"
           for r in runs):
        return "pending"
    return "green"


def red_check_names(runs: Iterable[Dict[str, Any]]) -> List[str]:
    return [str(r.get("name") or r.get("context") or "?") for r in runs
            if (r.get("conclusion") or r.get("state") or "").lower() in RED]


def foreign_commits(log: str) -> List[str]:
    """Commits not both authored and committed by aoc-bot, from `git log --format=%h|%an|%ae|%cn|%ce`."""
    bad = []
    for line in log.splitlines():
        if not line.strip():
            continue
        sha, an, ae, cn, ce = (line.split("|") + [""] * 5)[:5]
        if (an, ae, cn, ce) != (BOT, BOT_EMAIL, BOT, BOT_EMAIL):
            bad.append(f"{sha} author {an} <{ae}>, committer {cn} <{ce}>")
    return bad


def workflow_changes(paths: Iterable[str]) -> List[str]:
    return [p for p in paths if p.startswith(WORKFLOWS_DIR)]


def closes_line(body: str, issue: int) -> str:
    """The body, ending with "Closes #N" unless it already closes the issue."""
    if re.search(rf"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#{issue}\b", body):
        return body.rstrip() + "\n"
    return body.rstrip() + f"\n\nCloses #{issue}\n"


# --- GitHub as aoc-bot, and local git -----------------------------------------------

class GitHub:
    """gh and git as gh's active account, which ensure_is_bot() checks is aoc-bot."""

    def __init__(self):
        # A token in the environment would override gh's account: the active account is what counts.
        self.env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
        self.env["GH_PROMPT_DISABLED"] = "1"
        self.env["GIT_TERMINAL_PROMPT"] = "0"

    def run(self, args: List[str], cwd: Optional[Path] = None, check: bool = True,
            shown: str = "") -> subprocess.CompletedProcess:
        proc = subprocess.run(args, cwd=cwd, env=self.env, capture_output=True, text=True)
        if check and proc.returncode != 0:
            label = shown or " ".join(args[:4])
            raise TaskError(f"`{label} …` failed: {(proc.stderr or proc.stdout).strip()[-800:]}")
        return proc

    def gh(self, *args: str, check: bool = True) -> str:
        return self.run(["gh", *args], check=check, shown="gh " + " ".join(args[:3])).stdout

    def gh_json(self, *args: str) -> Any:
        out = self.gh(*args)
        return json.loads(out) if out.strip() else None

    def api(self, path: str, **params: Any) -> Any:
        fields = [x for k, v in params.items() for x in ("-f", f"{k}={v}")]
        return self.gh_json("api", "-X", "GET", path, *fields)

    def git(self, cwd: Path, *args: str) -> str:
        """git that talks to GitHub, with gh's credential."""
        return self.run(["git", *GH_CREDENTIAL, *args], cwd=cwd, shown="git " + " ".join(args[:3])).stdout

    def ensure_is_bot(self) -> None:
        proc = self.run(["gh", "api", "user", "--jq", ".login"], check=False)
        who = proc.stdout.strip()
        if proc.returncode != 0 or who != BOT:
            raise TaskError(f"gh is signed in as {who or 'nobody'}, not {BOT}: {SWITCH_HINT}")

    def default_branch(self, slug: str) -> str:
        return str(self.gh_json("api", f"repos/{slug}")["default_branch"])

    def main_state(self, slug: str) -> Tuple[str, str]:
        """(default branch, 'red' | 'pending' | 'green' | 'none') from its latest commit's checks."""
        branch = self.default_branch(slug)
        data = self.api(f"repos/{slug}/commits/{branch}/check-runs", per_page=100) or {}
        return branch, checks_state(data.get("check_runs") or [])

    def open_blockers(self, slug: str, number: int) -> Optional[List[int]]:
        """Open issues this one is "blocked by"; None when GitHub won't say."""
        proc = self.run(["gh", "api", f"repos/{slug}/issues/{number}/dependencies/blocked_by"], check=False)
        if proc.returncode != 0:
            return None
        return [int(i["number"]) for i in json.loads(proc.stdout or "[]") if i.get("state") == "open"]

    def ensure_labels(self, slug: str) -> List[str]:
        """Creates whichever of the skill's labels the repository lacks; returns their names."""
        have = {label["name"] for label in
                self.gh_json("label", "list", "-R", slug, "--limit", "500", "--json", "name") or []}
        made = []
        for name, (color, description) in LABELS.items():
            if name not in have:
                self.gh("label", "create", name, "-R", slug, "--color", color, "--description", description)
                made.append(name)
        return made

    def search(self, query: str) -> list:
        data = self.api("search/issues", q=query, per_page=100, sort="created", order="asc") or {}
        return data.get("items") or []


def git_local(cwd: Path, *args: str, check: bool = True) -> str:
    """git for commands that stay on this machine."""
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise TaskError(f"`git {' '.join(args[:3])} …` failed: {(proc.stderr or proc.stdout).strip()[-800:]}")
    return proc.stdout


def has_ref(clone: Path, ref: str) -> bool:
    return bool(git_local(clone, "rev-parse", "--verify", "--quiet", ref, check=False).strip())


def repo_of(item: dict) -> str:
    return item["repository_url"].split("/repos/", 1)[1]


# --- list ---------------------------------------------------------------------

def ready_issues(github: GitHub) -> list:
    found = []
    for item in github.search(f'user:{OWNER} is:issue is:open label:"{READY}"'):
        labels = {label["name"] for label in item.get("labels") or []}
        if labels & {WORKING, NEEDS_HUMAN}:
            continue
        slug = repo_of(item)
        found.append({
            "ref": f"{slug}#{item['number']}", "repo": slug, "number": item["number"],
            "title": item["title"], "opened": item["created_at"][:10], "url": item["html_url"],
            "mac_only": MAC_ONLY in labels, "blocked_by": github.open_blockers(slug, item["number"]),
        })
    return found


def agent_prs(github: GitHub) -> list:
    found = []
    for item in github.search(f"user:{OWNER} is:pr is:open author:{BOT}"):
        slug = repo_of(item)
        pr = github.gh_json("pr", "view", str(item["number"]), "-R", slug, "--json",
                            "headRefName,reviewDecision,statusCheckRollup") or {}
        reasons = []
        if pr.get("reviewDecision") == "CHANGES_REQUESTED":
            reasons.append("changes requested")
        red = red_check_names(pr.get("statusCheckRollup") or [])
        if red:
            reasons.append("red CI: " + ", ".join(red))
        found.append({
            "ref": f"{slug}#{item['number']}", "repo": slug, "number": item["number"],
            "title": item["title"], "url": item["html_url"], "branch": pr.get("headRefName"),
            "needs_fix": bool(reasons), "reasons": reasons, "review": pr.get("reviewDecision") or "none",
        })
    return found


def cmd_list(github: GitHub, args) -> None:
    issues, prs = ready_issues(github), agent_prs(github)
    mains = {slug: github.main_state(slug) for slug in sorted({x["repo"] for x in issues + prs})}
    if args.json:
        print(json.dumps({"issues": issues, "prs": prs,
                          "main": {k: {"branch": b, "state": s} for k, (b, s) in mains.items()}}, indent=2))
        return
    print("Ready issues, oldest first:")
    for x in issues:
        blocked = (f"  ⏸ blocked by {', '.join('#' + str(n) for n in x['blocked_by'])}"
                   if x["blocked_by"] else "")
        unknown = "  (couldn't read its blockers)" if x["blocked_by"] is None else ""
        mac = "  [runner:mac]" if x["mac_only"] else ""
        print(f"  {x['ref']}  {x['title']}  (opened {x['opened']}){mac}{blocked}{unknown}")
    if not issues:
        print("  none")
    print("\nAgent PRs:")
    for x in prs:
        state = ("🔧 needs a fix: " + "; ".join(x["reasons"])) if x["needs_fix"] else f"waiting (review: {x['review']})"
        print(f"  {x['ref']}  {x['title']}  [{x['branch']}]  {state}")
    if not prs:
        print("  none")
    if mains:
        print("\nDefault branches:")
        for slug, (branch, state) in mains.items():
            note = "  ← red: work only on the issue that fixes it" if state == "red" else ""
            print(f"  {slug}@{branch}: {state}{note}")


# --- claim and release -------------------------------------------------------------

def cmd_claim(github: GitHub, args) -> None:
    slug, number = parse_issue_ref(args.issue)
    made = github.ensure_labels(slug)
    if made:
        print(f"created labels in {slug}: {', '.join(made)}")
    issue = github.gh_json("issue", "view", str(number), "-R", slug, "--json", "state,title,labels,url")
    labels = {label["name"] for label in issue.get("labels") or []}
    if issue["state"] != "OPEN":
        raise TaskError(f"{slug}#{number} is {issue['state'].lower()}")
    if WORKING in labels:
        raise TaskError(f"{slug}#{number} is already claimed ({WORKING}): pick another")
    if NEEDS_HUMAN in labels:
        raise TaskError(f"{slug}#{number} is marked {NEEDS_HUMAN}: leave it for the owner")
    if READY not in labels:
        raise TaskError(f"{slug}#{number} isn't labelled {READY}: only the owner marks issues ready")
    blockers = github.open_blockers(slug, number)
    if blockers:
        raise TaskError(f"{slug}#{number} is blocked by open issue(s) " + ", ".join(f"#{n}" for n in blockers))

    branch, state = github.main_state(slug)
    github.gh("issue", "edit", str(number), "-R", slug, "--add-label", WORKING)
    github.gh("issue", "comment", str(number), "-R", slug, "--body", CLAIM_NOTE)
    print(f"✓ claimed {slug}#{number}: {issue['title']}")
    print(f"  {issue['url']}")
    print(f"  next: workspace {slug}#{number}   (branch {issue_branch(number, issue['title'])})")
    if blockers is None:
        print("  ⚠ couldn't read this issue's \"blocked by\" links: check them by hand")
    if state == "red":
        print(f"  ⚠ {slug}@{branch} is red: unless this issue is the fix for that, "
              "release it and work on the fix first")


def cmd_release(github: GitHub, args) -> None:
    slug, number = parse_issue_ref(args.issue)
    github.ensure_labels(slug)
    github.gh("issue", "edit", str(number), "-R", slug, "--remove-label", WORKING, "--add-label", NEEDS_HUMAN)
    github.gh("issue", "comment", str(number), "-R", slug, "--body",
              f"🤖 The Mac coding session stopped without a pull request.\n\n{args.reason}")
    print(f"✓ released {slug}#{number}: {WORKING} off, {NEEDS_HUMAN} on, reason posted")


# --- workspace ----------------------------------------------------------------

def prepare_clone(github: GitHub, slug: str) -> Path:
    clone = repo_dir(slug)
    if not clone.exists():
        WORK_ROOT.mkdir(parents=True, exist_ok=True)
        github.git(WORK_ROOT, "clone", "--quiet", f"https://github.com/{slug}.git", str(clone))
        print(f"cloned {slug} into {clone}")
    elif parse_repo_url(git_local(clone, "config", "--get", "remote.origin.url").strip()) != slug:
        raise TaskError(f"{clone} is a clone of something other than {slug}")
    for key, value in (("user.name", BOT), ("user.email", BOT_EMAIL), ("remote.origin.pushurl", NO_PUSH_URL)):
        git_local(clone, "config", key, value)
    dirty = git_local(clone, "status", "--porcelain").strip()
    if dirty:
        raise TaskError(f"{clone} has uncommitted changes; commit or stash them first:\n{dirty}")
    github.git(clone, "fetch", "--quiet", "--prune", "origin")
    return clone


def branch_for_issue(github: GitHub, clone: Path, slug: str, number: int, default: str) -> str:
    issue = github.gh_json("issue", "view", str(number), "-R", slug, "--json", "title,state")
    if issue["state"] != "OPEN":
        raise TaskError(f"{slug}#{number} is {issue['state'].lower()}")
    branch = issue_branch(number, issue["title"])
    if has_ref(clone, f"refs/heads/{branch}"):
        git_local(clone, "checkout", "--quiet", branch)
        ahead = git_local(clone, "rev-list", "--count", f"origin/{default}..{branch}").strip()
        print(f"picked up the existing branch {branch} ({ahead} commit(s) ahead of {default})")
    elif has_ref(clone, f"refs/remotes/origin/{branch}"):
        git_local(clone, "checkout", "--quiet", "-b", branch, "--track", f"origin/{branch}")
        print(f"checked out {branch} from GitHub, where an earlier session left it")
    else:
        git_local(clone, "checkout", "--quiet", "--no-track", "-b", branch, f"origin/{default}")
        print(f"created {branch} from the latest {default}")
    return branch


def branch_for_pr(github: GitHub, clone: Path, slug: str, number: int) -> str:
    pr = github.gh_json("pr", "view", str(number), "-R", slug, "--json",
                        "headRefName,state,author,isCrossRepository")
    branch = pr["headRefName"]
    if pr["state"] != "OPEN":
        raise TaskError(f"PR {slug}#{number} is {pr['state'].lower()}")
    if pr["author"]["login"] != BOT or pr["isCrossRepository"] or not branch.startswith(BRANCH_PREFIX):
        raise TaskError(f"PR {slug}#{number} isn't an agent PR (by {BOT}, on an {BRANCH_PREFIX} branch "
                        "of the same repository): the skill only fixes its own PRs")
    if has_ref(clone, f"refs/heads/{branch}"):
        git_local(clone, "checkout", "--quiet", branch)
        behind = int(git_local(clone, "rev-list", "--count", f"{branch}..origin/{branch}").strip())
        ahead = int(git_local(clone, "rev-list", "--count", f"origin/{branch}..{branch}").strip())
        if behind and ahead:
            raise TaskError(f"local {branch} and GitHub's have diverged in {clone}: sort that out by hand")
        if behind:
            git_local(clone, "merge", "--quiet", "--ff-only", f"origin/{branch}")
        if ahead:
            print(f"note: {ahead} local commit(s) on {branch} aren't on GitHub yet")
    else:
        git_local(clone, "checkout", "--quiet", "-b", branch, "--track", f"origin/{branch}")
    print(f"on {branch}, the branch of PR {slug}#{number}, up to date with GitHub")
    return branch


def runtime_hints(clone: Path) -> List[str]:
    hints = []
    for name in (".nvmrc", ".node-version"):
        if (clone / name).is_file():
            version = (clone / name).read_text(encoding="utf-8").strip()
            hints.append(f"Node {version} (from {name}): run every Node command through `$PY $CT node`, "
                         "e.g. `$PY $CT node node --version`")
            if not shutil.which("fnm"):
                hints.append("⚠ fnm isn't installed: `brew install fnm`, once")
            break
    if (clone / ".python-version").is_file():
        version = (clone / ".python-version").read_text(encoding="utf-8").strip()
        hints.append(f"Python {version} (from .python-version): uv sync, then uv run …")
    package = clone / "package.json"
    if package.is_file():
        scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}
        hints.append("check: `$PY $CT node npm ci && $PY $CT node npm run check`" if "check" in scripts
                     else "⚠ package.json has no `check` script: find the check in AGENTS.md")
    hints.append("AGENTS.md: " + ("read it first" if (clone / "AGENTS.md").is_file()
                                  else "⚠ missing: look for the build and test commands in README.md"))
    return hints


def cmd_workspace(github: GitHub, args) -> None:
    if args.pr:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.target):
            raise TaskError("with --pr, give the repository as OWNER/REPO")
        slug, number = args.target, args.pr
    else:
        slug, number = parse_issue_ref(args.target)
    clone = prepare_clone(github, slug)
    branch = (branch_for_pr(github, clone, slug, number) if args.pr
              else branch_for_issue(github, clone, slug, number, github.default_branch(slug)))
    print(f"\n✓ workspace: {clone}")
    print(f"  branch: {branch} (commits here are made as {BOT}; they leave only through `ship`)")
    for hint in runtime_hints(clone):
        print(f"  {hint}")


# --- ship -----------------------------------------------------------------------

def inspect_branch(github: GitHub, clone: Path) -> dict:
    slug = parse_repo_url(git_local(clone, "config", "--get", "remote.origin.url").strip())
    branch = git_local(clone, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if not branch.startswith(BRANCH_PREFIX):
        raise TaskError(f"on {branch!r}: ship only publishes {BRANCH_PREFIX} branches")
    dirty = git_local(clone, "status", "--porcelain").strip()
    if dirty:
        raise TaskError(f"uncommitted changes; commit them first:\n{dirty}")
    github.git(clone, "fetch", "--quiet", "--prune", "origin")
    default = github.default_branch(slug)
    base = git_local(clone, "merge-base", "HEAD", f"origin/{default}").strip()
    if not git_local(clone, "rev-list", f"{base}..HEAD").strip():
        raise TaskError(f"{branch} has no commits that {default} doesn't have")
    bad = foreign_commits(git_local(clone, "log", "--format=%h|%an|%ae|%cn|%ce", f"{base}..HEAD"))
    if bad:
        raise TaskError(f"commit(s) not made as {BOT}:\n  " + "\n  ".join(bad)
                        + "\n  The clone's own identity is aoc-bot, so this rewrites them: "
                        + f"git rebase --exec 'git commit --amend --no-edit --reset-author' {base[:12]}")
    workflows = workflow_changes(git_local(clone, "diff", "--name-only", f"{base}..HEAD").split())
    if workflows:
        raise TaskError("changes under .github/workflows/, which agents leave to the owner: "
                        + ", ".join(workflows) + ". Take them out and say what's needed in the report")
    return {"slug": slug, "branch": branch, "default": default, "base": base}


def privacy_gate(clone: Path, base: str, extra: Dict[str, str]) -> None:
    try:
        hits = privacy_scan.scan(str(clone), base, "HEAD", extra)
    except privacy.NotesMissing as e:
        raise TaskError(f"can't run the privacy check, so nothing was pushed: {e}")
    if hits:
        raise TaskError("the privacy check found these, so nothing was pushed:\n  "
                        + "\n  ".join(privacy_scan.report(h) for h in hits)
                        + "\n  Take them out, commit, and ship again")
    print("✓ privacy check: nothing found in the files, commit messages or PR text")


def push(github: GitHub, clone: Path, slug: str, branch: str) -> None:
    """Fast-forward only: a rejected push means GitHub has commits this clone doesn't."""
    github.git(clone, "push", "--quiet", f"https://github.com/{slug}.git", f"HEAD:refs/heads/{branch}")
    github.git(clone, "fetch", "--quiet", "origin")
    print(f"✓ pushed {branch} as {BOT}")


def open_pr(github: GitHub, info: dict, title: str, body: str) -> str:
    existing = github.gh_json("pr", "list", "-R", info["slug"], "--head", info["branch"], "--state", "open",
                              "--json", "url") or []
    if existing:
        return existing[0]["url"]
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(body)
    return github.gh("pr", "create", "-R", info["slug"], "--base", info["default"], "--head", info["branch"],
                     "--title", title, "--body-file", f.name).strip().splitlines()[-1]


def cmd_ship(github: GitHub, args) -> None:
    if args.issue and not (args.title and args.body_file):
        raise TaskError("--issue needs --title and --body-file")
    clone = args.workspace.expanduser().resolve()
    info = inspect_branch(github, clone)
    if args.issue:
        body = closes_line(args.body_file.read_text(encoding="utf-8"), args.issue)
        privacy_gate(clone, info["base"], {"PR title": args.title, "PR body": body})
        push(github, clone, info["slug"], info["branch"])
        url = open_pr(github, info, args.title, body)
    else:
        pr = github.gh_json("pr", "view", str(args.pr), "-R", info["slug"], "--json",
                            "headRefName,author,state,url")
        if pr["state"] != "OPEN" or pr["author"]["login"] != BOT or pr["headRefName"] != info["branch"]:
            raise TaskError(f"PR #{args.pr} isn't an open {BOT} PR on {info['branch']}")
        comment = args.comment_file.read_text(encoding="utf-8") if args.comment_file else ""
        privacy_gate(clone, info["base"], {"PR comment": comment} if comment else {})
        push(github, clone, info["slug"], info["branch"])
        if comment:
            github.gh("pr", "comment", str(args.pr), "-R", info["slug"], "--body-file", str(args.comment_file))
        url = pr["url"]
    print(f"✓ {url}")


# --- node -----------------------------------------------------------------------

NODE_SHIM = 'eval "$(fnm env --shell bash)" && fnm use --install-if-missing --silent-if-unchanged >&2 && exec "$@"'


def cmd_node(args) -> None:
    """Replaces this process with the command, on the .nvmrc Node when there is one."""
    if not args.command:
        raise TaskError("say which command to run, e.g. `node npm run check`")
    if any(Path(name).is_file() for name in (".nvmrc", ".node-version")):
        if not shutil.which("fnm"):
            raise TaskError("fnm isn't installed, so the pinned Node version can't be used: brew install fnm")
        os.execvp("bash", ["bash", "-c", NODE_SHIM, "coding_task-node", *args.command])
    os.execvp(args.command[0], args.command)


# --- main -----------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command_name", required=True)
    p = sub.add_parser("list", help="Ready issues, agent PRs to fix, and each default branch's state.")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("claim", help="Claim an agent:ready issue for this session.")
    p.add_argument("issue", help="OWNER/REPO#N or the issue's URL")
    p = sub.add_parser("release", help="Give a claim back, with needs:human and a reason.")
    p.add_argument("issue", help="OWNER/REPO#N or the issue's URL")
    p.add_argument("reason")
    p = sub.add_parser("workspace", help="Clone and branch for an issue, or for a fix round on an agent PR.")
    p.add_argument("target", help="OWNER/REPO#N for an issue, or OWNER/REPO with --pr")
    p.add_argument("--pr", type=int, help="an agent PR's number, for a fix round")
    p = sub.add_parser("ship", help="Check the branch, then push it as aoc-bot and open or update the PR.")
    p.add_argument("workspace", type=Path)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--issue", type=int, help="the issue this branch implements: opens its PR")
    mode.add_argument("--pr", type=int, help="the agent PR this fix round updates")
    p.add_argument("--title", help="PR title (with --issue)")
    p.add_argument("--body-file", type=Path, help="PR description (with --issue)")
    p.add_argument("--comment-file", type=Path, help="a comment for the PR (with --pr)")
    p = sub.add_parser("node", help="Run a command on the Node version in .nvmrc, through fnm.")
    p.add_argument("command", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


COMMANDS = {"list": cmd_list, "claim": cmd_claim, "release": cmd_release,
            "workspace": cmd_workspace, "ship": cmd_ship}


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        if args.command_name == "node":
            cmd_node(args)
            return 0
        github = GitHub()
        github.ensure_is_bot()
        COMMANDS[args.command_name](github, args)
    except TaskError as e:
        print(f"✗ {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
