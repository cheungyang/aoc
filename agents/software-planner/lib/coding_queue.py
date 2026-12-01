"""What coding.db holds that needs Elephant's attention.

The coding graph (graphs/coding) records what its ticks find in coding.db
(core/storage/coding_store.py): each project's last tick failure, each agent
PR's state, each deployment of a merge. The scan
(preconditions/coding_attention.py) reads the rows and hands them here: pure
functions over them, with the time passed in.

Each item has a kind and an event time, when it happened. The scan wakes
Elephant only for items whose event is newer than his last successful check,
and briefs him on the others as still open.

    tick_failed     an enabled project's tick fails: its `last_error`, since
                    `last_error_at`
    merge_refused   GitHub refused to merge an approved, green PR, which stays
                    open: its `last_reported` is merge-failed:<sha>
    needs_human     a PR handed to a person (status needs_human)
    deploy_failed   the project's latest deployment failed, or wasn't live in
                    time

Left out: PRs waiting for CI or for the approver's review, which the tick
reports in #software-dev itself, and a failed deployment that a later merge's
deployment superseded.
"""
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Sequence

from core.storage.coding_store import parse_utc

TICK_FAILED = "tick_failed"
MERGE_REFUSED = "merge_refused"
NEEDS_HUMAN = "needs_human"
DEPLOY_FAILED = "deploy_failed"
KINDS = (TICK_FAILED, MERGE_REFUSED, NEEDS_HUMAN, DEPLOY_FAILED)

# The start of a PR's `last_reported` once GitHub refused its merge (graphs/coding/nodes/watch.py).
MERGE_FAILED = "merge-failed:"
# How much of an error the findings quote.
MESSAGE_CHARS = 600
# How many new items the run's reason names before it counts the rest.
REASON_ITEMS = 3
HOUR = 3600

Row = Mapping[str, Any]


@dataclass(frozen=True)
class Item:
    """One thing in coding.db that needs Elephant (module docstring)."""
    project: str                         # owner/repo
    kind: str
    event_at: float                      # when it happened, epoch seconds
    pr: int = 0                          # the PR, or the one whose merge a deployment is of; 0 for none
    title: str = ""                      # the PR's title
    sha: str = ""                        # the commit a deployment is of
    message: str = ""                    # what went wrong, clipped
    url: str = ""                        # the PR's

    @property
    def name(self) -> str:
        """`owner/repo#6` for an item about a PR, or the project alone."""
        return f"{self.project}#{self.pr}" if self.pr else self.project

    def is_new(self, last_success_at: Optional[float]) -> bool:
        """Whether it happened after Elephant's last successful check: always, before his first."""
        return last_success_at is None or self.event_at > last_success_at

    def summary(self, now: float) -> str:
        """The item in one line, for the still-open list."""
        if self.kind in (MERGE_REFUSED, NEEDS_HUMAN):
            what = f'"{self.title}"'
        else:
            what = _clip((self.message.splitlines() or [""])[0], 120)
        return f"{self.name} · {self.kind} · {ago(now - self.event_at)} ago: {what}"

    def details(self, now: float) -> List[str]:
        """The item's lines in the findings, when it's new."""
        when = ago(now - self.event_at)
        if self.kind == TICK_FAILED:
            return [f"its tick fails, since {when} ago:", *self.message.splitlines()]
        if self.kind == DEPLOY_FAILED:
            return [f"the deployment of {self.sha[:7]} failed {when} ago:", *self.message.splitlines()]
        if self.kind == MERGE_REFUSED:
            first = f'GitHub refused to merge "{self.title}" {when} ago, though it\'s approved and green'
        else:
            first = f'"{self.title}" was handed to a person {when} ago'
        return [first, f"PR: {self.url}"] if self.url else [first]


def attention_items(projects: Sequence[Row], prs: Sequence[Row], deployments: Sequence[Row]) -> List[Item]:
    """What in coding.db needs Elephant: tick failures, then PRs, then failed deployments.

    The rows are coding.db's, as CodingStore returns them: its projects, PRs and deployments.
    """
    items = [_tick_failed(project) for project in projects if project["enabled"] and project["last_error"]]
    items += [item for item in map(_pr_item, prs) if item is not None]
    items += [_deploy_failed(deployment) for deployment in latest_deployments(deployments)
              if deployment["status"] == "failed"]
    return items


def latest_deployments(deployments: Sequence[Row]) -> List[Row]:
    """Each project's latest deployment: the one no later merge has superseded."""
    latest = {deployment["project"]: deployment for deployment in sorted(deployments, key=lambda d: d["started_at"])}
    return list(latest.values())


def describe(new: Sequence[Item]) -> str:
    """The run's reason, for the scheduler's log: what's new, by name and kind."""
    shown = "; ".join(f"{item.name} {item.kind}" for item in new[:REASON_ITEMS])
    more = f" and {len(new) - REASON_ITEMS} more" if len(new) > REASON_ITEMS else ""
    return f"{len(new)} new: {shown}{more}"


def findings(new: Sequence[Item], still_open: Sequence[Item], now: float) -> str:
    """The findings: each new item in full, then the still-open ones in a line each."""
    lines = [f"New since your last check ({len(new)}):"]
    for number, item in enumerate(new, 1):
        lines.append(f"{number}. {item.name} · {item.kind}")
        lines += [f"   {line}" for line in item.details(now)]
    if still_open:
        lines += ["", f"Still open from before ({len(still_open)}):"]
        lines += [f"- {item.summary(now)}" for item in still_open]
    return "\n".join(lines)


def ago(seconds: float) -> str:
    """A span of time in words: "40 min", "5 h", "3 d"."""
    seconds = max(0.0, float(seconds))
    if seconds < HOUR:
        return f"{max(1, int(seconds // 60))} min"
    if seconds < 48 * HOUR:
        return f"{int(seconds // HOUR)} h"
    return f"{int(seconds // (24 * HOUR))} d"


def _tick_failed(project: Row) -> Item:
    return Item(project=project["slug"], kind=TICK_FAILED, event_at=_epoch(project.get("last_error_at")),
                message=_clip(project["last_error"].strip(), MESSAGE_CHARS))


def _pr_item(pr: Row) -> Optional[Item]:
    """The PR's item: handed to a person, or open with its merge refused; None otherwise."""
    if pr["status"] == "needs_human":
        kind = NEEDS_HUMAN
    elif pr["status"] == "open" and pr["last_reported"].startswith(MERGE_FAILED):
        kind = MERGE_REFUSED
    else:
        return None
    return Item(project=pr["project"], kind=kind, event_at=_epoch(pr.get("reported_at") or pr["updated_at"]),
                pr=pr["number"], title=pr["title"], url=pr["url"])


def _deploy_failed(deployment: Row) -> Item:
    return Item(project=deployment["project"], kind=DEPLOY_FAILED, event_at=_epoch(deployment.get("finished_at")),
                pr=deployment.get("pr") or 0, sha=deployment["sha"],
                message=_clip((deployment.get("detail") or "no reason recorded").strip(), MESSAGE_CHARS))


def _epoch(text: Optional[str]) -> float:
    """A time coding.db wrote, in epoch seconds; 0 when there is none."""
    return parse_utc(text).timestamp() if text else 0.0


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
