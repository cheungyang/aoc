"""task_update: update a single task's status by ID in vault or TickTick markdown files."""
import json
from typing import Literal

from langchain_core.tools import tool

from core.knowledge.tasks.recurrence import UnsupportedRecurrenceError
from core.knowledge.tasks.update import TaskUpdateError, update_task_status
from core.loaders.tools_loader import ToolsLoader
from core.runtime.foundation.context import try_context
from core.tooling import display_path, format_tool_response, get_local_now

TaskStatus = Literal["todo", "in_progress", "completed", "dropped"]

# Updating a task always writes; read-only replay (scripts/voice_dryrun.py) refuses it.
READ_ACTIONS = ()
WRITE_ACTIONS = ("update",)


class _PermissionDenied(TaskUpdateError):
    """Raised when the running agent lacks permission to update the resolved task file."""


@tool
def task_update(
    task_id: str,
    status: TaskStatus,
) -> str:
    """Update a single task's status by ID in its PKM markdown file (vault or TickTick) and re-index that file.

    Look up `task_id` first with `task_query`. The tool finds the task's file from tasks.db,
    replaces only its checkbox (`[ ]`, `[/]`, `[x]`, `[-]`), adds or removes the completion (`✅`)
    or drop (`❌`) date, and—if the task is recurring (`🔁`) and being closed (`completed` or
    `dropped`) from an open state—inserts the next occurrence directly above with shifted dates
    (skipping missed occurrences when closed late).

    Args:
        task_id: The task ID from `task_query` (an `aoc_id` or `ticktick_id`).
        status: The new status: 'todo' (`[ ]`), 'in_progress' (`[/]`), 'completed' (`[x]`), or 'dropped' (`[-]`).
    """
    ctx = try_context()
    if ctx is None:
        return format_tool_response(
            "task_update",
            payload="",
            errors="Error: no active execution context; this tool must be called from an agent run.",
        )

    tools_loader = ToolsLoader()
    if tools_loader.get_tool_permissions(ctx, "task_update") is None:
        tools_loader.check_permission(ctx, "task_update", "update")
        return format_tool_response(
            "task_update",
            payload="",
            errors=f"Error: Agent '{ctx.agent_id}' does not have permission to use task_update.",
        )

    def _check_path(full_path: str) -> None:
        if not tools_loader.check_permission(ctx, "task_update", "update", full_path):
            raise _PermissionDenied(
                f"Agent '{ctx.agent_id}' does not have permission to update task in {display_path(full_path)}."
            )

    try:
        result = update_task_status(
            task_id=task_id,
            new_status=status,
            today=get_local_now().date(),
            permission_check=_check_path,
        )
        return format_tool_response(
            "task_update",
            payload=json.dumps(result.as_dict(), indent=2, ensure_ascii=False),
        )
    except (TaskUpdateError, UnsupportedRecurrenceError) as e:
        return format_tool_response("task_update", payload="", errors=f"Error: {e}")
    except Exception as e:
        return format_tool_response("task_update", payload="", errors=f"Error in task_update: {e}")
