"""A tick's input and output, for scripts/coding_tick.py and graphs_loader."""
from typing import Any, Dict, Optional


def prepare_input(query: str = "", caller: Optional[str] = None, *, project: str = "", db_path: str = "",
                  github: Any = None, dry_run: bool = False, **kwargs: Any) -> Dict[str, Any]:
    """The input of one tick for `project` (owner/repo), or for the project the query names.

    `caller` and other keywords are what graphs_loader passes every graph; a tick doesn't use them.
    `github` replaces the client the scheduler would make; `dry_run` has it record writes instead.
    """
    return {"slug": project or query.strip(), "db_path": db_path, "github": github, "dry_run": dry_run,
            "report": []}


def format_output(state: Dict[str, Any]) -> str:
    """The tick's lines; "" when it had nothing to say, which the runner posts as nothing."""
    return "\n".join(line for line in state.get("report") or [] if line.strip())
