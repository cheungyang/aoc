"""scheduler: loads the project this tick is for, and the GitHub client the tick acts through.

That is all it does in 3a. The client is the one the caller put in the state,
if any (a test's fake); otherwise one acting as the project's push identity
(utils/github.client_for). For a dry run it is wrapped so that it records the
writes instead of making them (DryRunGitHub).
"""
from typing import Any, Dict

from core.storage.coding_store import CodingStore
from graphs.coding.schemas import CodingState
from graphs.coding.utils.github import DryRunGitHub, client_for


async def scheduler_node(state: CodingState) -> Dict[str, Any]:
    project = CodingStore(state.get("db_path") or None).project(state["slug"])
    if project is None:
        raise LookupError(f"there is no project {state['slug']!r} in coding.db")
    github = state.get("github") or client_for(project)
    if state.get("dry_run"):
        github = DryRunGitHub(github)
    return {"project": project, "github": github}
