"""The lines a coding tick posts: short, human, and each starting with the project's name.

The script-executor posts the tick's stdout to #software-dev as it is, so each
line has to make sense alone in the channel, and a tick that did nothing says
nothing. A PR is always named the same way: #6 "Show progress through the deck".
"""
import re
from typing import Any, Dict, Optional

# A project, PR, check run or deployment, as coding.db or the GitHub client gives it.
Row = Dict[str, Any]

# How much of an error or a deployer's answer a line quotes.
DETAIL_CHARS = 200


def say(project: Row, text: str) -> str:
    return f"{project['name']}: {text}"


def named(pr: Row) -> str:
    """#6 "Show progress through the deck", or #6 with no title."""
    return f"#{pr['number']} \"{pr['title']}\"" if pr.get("title") else f"#{pr['number']}"


def brief(text: Any) -> str:
    """`text` on one line, cut to DETAIL_CHARS."""
    flat = re.sub(r"\s+", " ", str(text)).strip()
    return flat if len(flat) <= DETAIL_CHARS else flat[:DETAIL_CHARS - 1] + "…"


def _deploying(deploying: bool) -> str:
    return ", deploying" if deploying else ""


# -- PRs -----------------------------------------------------------------------

def merged(project: Row, pr: Row, deploying: bool) -> str:
    return say(project, f"merged {named(pr)}{_deploying(deploying)}")


def merged_elsewhere(project: Row, pr: Row, by: str, deploying: bool) -> str:
    who = f" by {by}" if by else ""
    return say(project, f"{named(pr)} was merged{who}{_deploying(deploying)}")


def closed(project: Row, pr: Row, released: Optional[int]) -> str:
    note = f"; took agent:working off #{released}" if released else ""
    return say(project, f"{named(pr)} was closed without merging{note}")


def waiting(project: Row, pr: Row) -> str:
    return say(project, f"{named(pr)} is green and waiting for your review: {pr['url']}")


def red(project: Row, pr: Row, run: Row) -> str:
    conclusion = run.get("conclusion") or "failure"
    ended = "failed" if conclusion == "failure" else f"ended {conclusion}"
    return say(project, f"{named(pr)}: its `check` {ended}: {run.get('url') or pr['url']}")


def changes_requested(project: Row, pr: Row, by: str) -> str:
    return say(project, f"{named(pr)}: {by} requested changes: {pr['url']}")


def missing(project: Row, pr: Row) -> str:
    return say(project, f"{named(pr)} has no `check` run on {pr['head_sha'][:7]}: {pr['url']}")


def draft_approved(project: Row, pr: Row) -> str:
    return say(project, f"{named(pr)} is approved and green, but it's a draft, so it wasn't merged")


def merge_failed(project: Row, pr: Row, error: Any) -> str:
    return say(project, f"couldn't merge {named(pr)}: {brief(error)}")


def unchecked(project: Row, pr: Row, error: Any) -> str:
    return say(project, f"couldn't check {named(pr)}: {brief(error)}")


def branch_kept(project: Row, branch: str, error: Any) -> str:
    return say(project, f"couldn't delete branch {branch}: {brief(error)}")


# -- deployments ---------------------------------------------------------------

def deployed(project: Row, deployment: Row, url: str) -> str:
    pr = f" (#{deployment['pr']})" if deployment.get("pr") else ""
    return say(project, f"deployed {url or deployment['sha'][:7]}{pr}")


def deploy_failed(project: Row, deployment: Row, detail: Any, log_url: str = "") -> str:
    sha7 = deployment["sha"][:7]
    what = f"#{deployment['pr']} ({sha7})" if deployment.get("pr") else sha7
    return say(project, f"deploying {what} failed: {brief(detail)}" + (f" {log_url}" if log_url else ""))


def not_commented(project: Row, number: int, error: Any) -> str:
    return say(project, f"couldn't post the live URL on #{number}: {brief(error)}")


# -- the tick ------------------------------------------------------------------

def tick_failed(project: Row, error: Any) -> str:
    return say(project, f"the tick failed: {brief(error)}")
