"""deploy: advances each pending deployment of the project, with the deployers in utils/deploy.

`watch` asks for a deployment of the merge commit when it records a merge in a
project that deploys. This never waits: once per tick it
asks the deployer for the project's `deploy_backend` (graphs/coding/utils/deploy:
GitHub Pages, or any deploy that reports to a GitHub environment) where the
commit has got to, and records the answer:

- live: `deployed`, with its URL, which the tick reports and posts on the PR;
- failed, or not live within 30 minutes of the merge: `failed`, with why;
- still on its way: nothing is said. Not being able to find out (GitHub
  unreachable) isn't a failure either, until the 30 minutes are up.

It runs before `watch`, so a merge's deployment is first asked about on the
next tick; a Pages build takes a minute or two anyway.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from core.storage.coding_store import CodingStore, parse_utc
from graphs.coding.utils.deploy import (
    FAILED,
    LIVE,
    DeployTarget,
    UnknownDeployBackendError,
    deploy_configured,
    get_deployer,
)
from graphs.coding.schemas import CodingState, Project
from graphs.coding.utils import report
from graphs.coding.utils.github import GitHubError

# Long enough for a Pages build behind a busy Actions queue, short
# enough that a deploy workflow that never runs is reported the same afternoon.
TIMEOUT_MINUTES = 30


def deploy_config(project: Project) -> Dict[str, Any]:
    """The project's deploy settings, as the deployers read them."""
    return {"backend": project["deploy_backend"], "environment": project["deploy_environment"]}


def timed_out(deployment: Dict[str, Any]) -> bool:
    return datetime.now(timezone.utc) - parse_utc(deployment["started_at"]) > timedelta(minutes=TIMEOUT_MINUTES)


async def deploy_node(state: CodingState) -> Dict[str, Any]:
    project, github = state["project"], state["github"]
    config = deploy_config(project)
    if not deploy_configured(config):
        return {"report": []}
    store = CodingStore(state.get("db_path") or None)
    lines: List[str] = []
    for deployment in store.deployments(project["slug"], status="pending"):
        lines += await _advance(store, project, github, config, deployment)
    return {"report": lines}


async def _advance(store: CodingStore, project: Project, github: Any, config: Dict[str, Any],
                   deployment: Dict[str, Any]) -> List[str]:
    try:
        deployer = get_deployer(config)
    except UnknownDeployBackendError as e:
        return _fail(store, project, deployment, str(e))

    # The watchers find a deployment by its commit; `branch` is for drivers, which the graph doesn't use yet.
    status = await deployer.advance(DeployTarget(repo=project["slug"], sha=deployment["sha"], branch="",
                                                 config=config, push_identity=github.identity))
    if status.state == LIVE:
        store.finish_deployment(project["slug"], deployment["sha"], "deployed",
                                url=status.url or None, detail=status.detail or None)
        lines = [report.deployed(project, deployment, status.url)]
        return lines + await _post_url(project, github, deployment, status.url)
    if status.state == FAILED:
        return _fail(store, project, deployment, status.detail or "no reason given", status.log_url)
    if timed_out(deployment):
        why = status.infra_error or status.detail or "no answer"
        return _fail(store, project, deployment, f"not live within {TIMEOUT_MINUTES} minutes ({why})",
                     status.log_url)
    store.note_deployment(project["slug"], deployment["sha"], status.infra_error or status.detail or None)
    return []


def _fail(store: CodingStore, project: Project, deployment: Dict[str, Any], detail: str,
          log_url: str = "") -> List[str]:
    store.finish_deployment(project["slug"], deployment["sha"], "failed", detail=f"{detail} {log_url}".strip())
    return [report.deploy_failed(project, deployment, detail, log_url)]


async def _post_url(project: Project, github: Any, deployment: Dict[str, Any], url: str) -> List[str]:
    """Says on the PR where its change is live; a line for the report if that fails."""
    if not deployment["pr"]:
        return []
    note = f"Deployed {deployment['sha'][:7]}" + (f": {url}" if url else ".")
    try:
        await github.comment(project["slug"], deployment["pr"], note)
    except GitHubError as e:
        return [report.not_commented(project, deployment["pr"], e)]
    return []
