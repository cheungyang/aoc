"""Single-task status updates in PKM markdown files (vault and TickTick).

Looks up the task in `tasks.db`, locates its unique line by ID in the source
file, rewrites the checkbox and completion/drop date, optionally inserts the
next occurrence above for recurring (`🔁`) tasks, writes atomically, and
re-indexes that single file in `tasks.db`.
"""
import os
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.knowledge.tasks.parser import (
    AOC_ID_REGEX,
    DATE_CREATED_REGEX,
    DATE_DUE_REGEX,
    DATE_SCHEDULED_REGEX,
    DATE_START_REGEX,
    TICKTICK_ID_REGEX,
    TRAILING_LINK_REGEX,
    extract_id,
    generate_aoc_id,
    is_task_line,
)
from core.knowledge.tasks.recurrence import (
    UnsupportedRecurrenceError,
    extract_recurrence,
    has_recurrence_marker,
    next_task_dates,
    parse_recurrence,
)
from core.knowledge.tasks.sync import (
    _atomic_write_file,
    get_pkm_dir,
    process_file,
    task_root_dirs,
    task_source_type,
)
from core.storage.tasks import TasksStore

STATUS_TO_CHAR = {
    "todo": " ",
    "in_progress": "/",
    "completed": "x",
    "dropped": "-",
}

CHAR_TO_STATUS = {
    " ": "todo",
    "/": "in_progress",
    "x": "completed",
    "X": "completed",
    "-": "dropped",
}

OPEN_STATUSES = ("todo", "in_progress")
CLOSED_STATUSES = ("completed", "dropped")

_CHECKBOX_LINE_REGEX = re.compile(r"^(\s*[-*]\s*\[)([ xX\-/])(\]\s*)(.*)$")
_CLOSED_DATE_REGEX = re.compile(r"\s*[✅❌]\s*\d{4}-\d{2}-\d{2}")
_TRAILING_AOC_COMMENT_REGEX = re.compile(
    r"\s*(%%\s*aoc_id\s+[a-zA-Z0-9_\-]+\s*%%|%%\[?aoc_id::?\s*[a-zA-Z0-9_\-]+\]?%%|\[aoc_id::\s*[a-zA-Z0-9_\-]+\])\s*$"
)


class TaskUpdateError(Exception):
    """Base error for recoverable task update failures."""


class InvalidTaskStatusError(TaskUpdateError):
    """Raised when the requested status is not one of the four valid statuses."""


class TaskNotFoundError(TaskUpdateError):
    """Raised when no row with the requested ID exists in tasks.db."""


class InvalidTaskPathError(TaskUpdateError):
    """Raised when a task's source path escapes allowed PKM task roots."""


class TaskLocateError(TaskUpdateError):
    """Raised when the task ID is missing from or duplicated in the target file."""


class InvalidTaskDateError(TaskUpdateError):
    """Raised when a recurring task carries a malformed calendar date (e.g. 2026-02-30)."""


@dataclass(frozen=True)
class TaskUpdateResult:
    task_id: str
    source: str
    source_type: str
    line_number: int
    old_status: str
    new_status: str
    changed: bool
    old_line: str
    new_line: str
    next_task_id: Optional[str] = None
    next_task_line: Optional[str] = None
    next_dates: Optional[Dict[str, Optional[str]]] = None
    skipped_occurrences: int = 0

    def as_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "task_id": self.task_id,
            "source": self.source,
            "source_type": self.source_type,
            "line_number": self.line_number,
            "old_status": self.old_status,
            "new_status": self.new_status,
            "changed": self.changed,
            "old_line": self.old_line,
            "new_line": self.new_line,
        }
        if self.next_task_line is not None:
            next_info: Dict[str, Any] = {
                "id": self.next_task_id,
                "line_number": self.line_number - 1,
                "line": self.next_task_line,
                "dates": self.next_dates or {},
            }
            if self.skipped_occurrences:
                next_info["skipped_occurrences"] = self.skipped_occurrences
            payload["next_occurrence"] = next_info
        return payload


def _split_eol(line: str) -> Tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    return line, ""


def _strip_closed_dates(content: str) -> str:
    cleaned = _CLOSED_DATE_REGEX.sub("", content)
    return cleaned.strip(" ") if content.lstrip(" ").startswith(("✅", "❌")) else cleaned.rstrip(" ")


def _insert_closed_date(content: str, marker: str, day_iso: str, id_type: Optional[str]) -> str:
    """Inserts `✅ YYYY-MM-DD` or `❌ YYYY-MM-DD` matching vault / TickTick conventions.

    - TickTick lines (carrying `ticktick_id`) keep `✅`/`❌` at the end after `%%[ticktick_id:: ...]%%`.
    - Vault lines with a trailing `%% aoc_id ... %%` comment place `✅`/`❌` right before that comment.
    - All other lines append `✅`/`❌` at the end.
    """
    if id_type != "ticktick":
        m = _TRAILING_AOC_COMMENT_REGEX.search(content)
        if m:
            before = content[:m.start()].rstrip(" ")
            comment = m.group(1)
            return f"{before} {marker} {day_iso} {comment}" if before else f"{marker} {day_iso} {comment}"
    base = content.rstrip(" ")
    return f"{base} {marker} {day_iso}" if base else f"{marker} {day_iso}"


def _parse_iso_date(match: Optional[re.Match], label: str) -> Optional[date]:
    if not match:
        return None
    raw = match.group(1)
    try:
        return date.fromisoformat(raw)
    except ValueError as e:
        raise InvalidTaskDateError(f"Task has invalid {label} date '{raw}'.") from e


def rewrite_task_line(line: str, new_status: str, today: date) -> Tuple[str, str, bool]:
    """Rewrites a task line's checkbox and completion/drop date.

    Returns `(updated_line, old_status, changed)`.
    """
    if new_status not in STATUS_TO_CHAR:
        raise InvalidTaskStatusError(
            f"Invalid status '{new_status}'. Expected one of: {', '.join(STATUS_TO_CHAR)}."
        )

    body, eol = _split_eol(line)
    m = _CHECKBOX_LINE_REGEX.match(body)
    if not m:
        raise TaskLocateError(f"Line is not a valid markdown task checkbox: {body!r}")

    prefix_open, old_char, prefix_close, content = m.groups()
    old_status = CHAR_TO_STATUS[old_char]
    if old_status == new_status:
        return line, old_status, False

    _, id_type = extract_id(body)
    cleaned_content = _strip_closed_dates(content)
    day_iso = today.isoformat()

    if new_status == "completed":
        updated_content = _insert_closed_date(cleaned_content, "✅", day_iso, id_type)
    elif new_status == "dropped":
        updated_content = _insert_closed_date(cleaned_content, "❌", day_iso, id_type)
    else:
        updated_content = cleaned_content

    new_char = STATUS_TO_CHAR[new_status]
    return f"{prefix_open}{new_char}{prefix_close}{updated_content}{eol}", old_status, True


def build_next_occurrence(
    original_line: str,
    today: date,
    source_type: str,
    new_id: Optional[str] = None,
) -> Tuple[str, Optional[str], Dict[str, Optional[str]], int]:
    """Builds the open next-occurrence line to insert above a closed recurring task.

    Returns `(next_line, next_task_id, next_dates_dict, skipped_occurrences)`.
    Raises `UnsupportedRecurrenceError` or `InvalidTaskDateError` if the line's
    recurrence rule or calendar dates cannot be parsed.
    """
    body, eol = _split_eol(original_line)
    m = _CHECKBOX_LINE_REGEX.match(body)
    if not m:
        raise TaskLocateError(f"Line is not a valid markdown task checkbox: {body!r}")

    prefix_open, _, prefix_close, content = m.groups()
    rule_text = extract_recurrence(content)
    rule = parse_recurrence(rule_text)

    due_m = DATE_DUE_REGEX.search(content)
    sched_m = DATE_SCHEDULED_REGEX.search(content)
    start_m = DATE_START_REGEX.search(content)

    due_d = _parse_iso_date(due_m, "due")
    sched_d = _parse_iso_date(sched_m, "scheduled")
    start_d = _parse_iso_date(start_m, "start")

    shifted = next_task_dates(due=due_d, scheduled=sched_d, start=start_d, rule=rule, today=today)

    next_content = _strip_closed_dates(content)
    if shifted.due is not None:
        next_content = DATE_DUE_REGEX.sub(f"📅 {shifted.due.isoformat()}", next_content, count=1)
    if shifted.scheduled is not None:
        next_content = DATE_SCHEDULED_REGEX.sub(f"⏳ {shifted.scheduled.isoformat()}", next_content, count=1)
    if shifted.start is not None:
        next_content = DATE_START_REGEX.sub(f"🛫 {shifted.start.isoformat()}", next_content, count=1)
    if DATE_CREATED_REGEX.search(next_content):
        next_content = DATE_CREATED_REGEX.sub(f"➕ {today.isoformat()}", next_content, count=1)

    _, id_type = extract_id(body)
    assigned_id: Optional[str] = None

    if id_type == "aoc":
        assigned_id = new_id or generate_aoc_id()
        next_content = AOC_ID_REGEX.sub(f"%% aoc_id {assigned_id} %%", next_content, count=1)
    elif id_type == "ticktick":
        # Never duplicate a TickTick task ID or deep link onto a new occurrence.
        next_content = re.sub(r"\s*" + TICKTICK_ID_REGEX.pattern, "", next_content)
        next_content = re.sub(r"\s*" + TRAILING_LINK_REGEX.pattern, "", next_content, flags=re.IGNORECASE)
        if source_type == "vault":
            assigned_id = new_id or generate_aoc_id()
            next_content = f"{next_content.rstrip()} %% aoc_id {assigned_id} %%"
    elif source_type == "vault":
        assigned_id = new_id or generate_aoc_id()
        next_content = f"{next_content.rstrip()} %% aoc_id {assigned_id} %%"

    next_eol = eol or "\n"
    next_line = f"{prefix_open} {prefix_close}{next_content.rstrip()}{next_eol}"

    next_dates = {
        "start_date": shifted.start.isoformat() if shifted.start else None,
        "scheduled_date": shifted.scheduled.isoformat() if shifted.scheduled else None,
        "due_date": shifted.due.isoformat() if shifted.due else None,
    }
    return next_line, assigned_id, next_dates, shifted.skipped


def resolve_task_path(pkm_dir: str, source: str) -> Tuple[str, str, str]:
    """Resolves `source` (relative to `pkm_dir`) to a file the task sync indexes.

    The scope is the sync's own (`TASK_ROOTS` in sync.py), so task_update can edit
    exactly the files task_query can see: a folder added there is covered here too.
    Rejects path escapes, the folders the sync skips, non-markdown files, and
    missing files.
    Returns `(full_path, rel_path, source_type)`.
    """
    if not source or os.path.isabs(source):
        raise InvalidTaskPathError(f"Invalid task source path: '{source}'.")

    pkm_root = os.path.realpath(os.path.expanduser(pkm_dir))
    full_path = os.path.realpath(os.path.join(pkm_root, source))

    source_type = task_source_type(pkm_root, full_path)
    if source_type is None:
        roots = ", ".join("pkm/" + os.path.relpath(d, pkm_root) for d in task_root_dirs(pkm_root))
        raise InvalidTaskPathError(
            f"Task source '{source}' is not a file the task index covers ({roots})."
        )

    rel_path = os.path.relpath(full_path, pkm_root)
    if not os.path.isfile(full_path):
        raise TaskLocateError(
            f"Task file '{rel_path}' does not exist. The task index may be stale; run task_query(action='sync')."
        )

    return full_path, rel_path, source_type


def locate_task_line(lines: List[str], task_id: str, source: str) -> int:
    """Returns the unique 0-based index of the task line carrying `task_id`."""
    matches = [
        idx for idx, line in enumerate(lines)
        if is_task_line(line) and extract_id(line)[0] == task_id
    ]
    if not matches:
        raise TaskLocateError(
            f"Task '{task_id}' was not found in '{source}'. "
            "The task index may be stale; run task_query(action='sync') and retry."
        )
    if len(matches) > 1:
        nums = ", ".join(str(i + 1) for i in matches)
        raise TaskLocateError(
            f"Task '{task_id}' appears {len(matches)} times in '{source}' (lines {nums}). "
            "Refusing to guess; resolve the duplicate ID first."
        )
    return matches[0]


def _reindex_file(store: TasksStore, full_path: str, rel_path: str, source_type: str) -> None:
    parsed_tasks, _ = process_file(full_path, rel_path, source_type, dry_run=False)
    with store.connect() as conn:
        store.init(conn)
        store.upsert_tasks(parsed_tasks, conn=conn)
        store.prune_file(rel_path, [t["id"] for t in parsed_tasks], conn=conn)


def update_task_status(
    task_id: str,
    new_status: str,
    *,
    pkm_dir: Optional[str] = None,
    db_path: Optional[str] = None,
    today: Optional[date] = None,
    permission_check: Optional[Callable[[str], None]] = None,
) -> TaskUpdateResult:
    """Updates one task's status by ID in its markdown file and re-indexes that file."""
    clean_id = (task_id or "").strip()
    if not clean_id:
        raise TaskNotFoundError("'task_id' is required.")
    if new_status not in STATUS_TO_CHAR:
        raise InvalidTaskStatusError(
            f"Invalid status '{new_status}'. Expected one of: {', '.join(STATUS_TO_CHAR)}."
        )

    pkm_dir = pkm_dir or get_pkm_dir()
    today = today or date.today()

    store = TasksStore(db_path)
    with store.connect() as conn:
        store.init(conn)
        task = store.get_task(clean_id, conn=conn)
    if not task:
        raise TaskNotFoundError(
            f"Task not found with ID '{clean_id}'. Run task_query(action='sync') if it was just added."
        )

    full_path, rel_path, source_type = resolve_task_path(pkm_dir, task["source"])
    if permission_check is not None:
        permission_check(full_path)

    with open(full_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

    idx = locate_task_line(lines, clean_id, rel_path)
    original_line = lines[idx]

    updated_line, old_status, changed = rewrite_task_line(original_line, new_status, today)
    if not changed:
        if task.get("status") != old_status:
            _reindex_file(store, full_path, rel_path, source_type)
        return TaskUpdateResult(
            task_id=clean_id,
            source=rel_path,
            source_type=source_type,
            line_number=idx + 1,
            old_status=old_status,
            new_status=new_status,
            changed=False,
            old_line=original_line.rstrip("\r\n"),
            new_line=original_line.rstrip("\r\n"),
        )

    next_line: Optional[str] = None
    next_id: Optional[str] = None
    next_dates: Optional[Dict[str, Optional[str]]] = None
    skipped = 0

    body_without_eol = _split_eol(original_line)[0]
    should_spawn_next = (
        old_status in OPEN_STATUSES
        and new_status in CLOSED_STATUSES
        and has_recurrence_marker(body_without_eol)
    )
    if should_spawn_next:
        next_line, next_id, next_dates, skipped = build_next_occurrence(
            original_line, today=today, source_type=source_type
        )
        new_lines = lines[:idx] + [next_line, updated_line] + lines[idx + 1:]
        final_line_number = idx + 2
    else:
        new_lines = lines[:idx] + [updated_line] + lines[idx + 1:]
        final_line_number = idx + 1

    _atomic_write_file(full_path, new_lines)
    _reindex_file(store, full_path, rel_path, source_type)

    return TaskUpdateResult(
        task_id=clean_id,
        source=rel_path,
        source_type=source_type,
        line_number=final_line_number,
        old_status=old_status,
        new_status=new_status,
        changed=True,
        old_line=original_line.rstrip("\r\n"),
        new_line=updated_line.rstrip("\r\n"),
        next_task_id=next_id,
        next_task_line=next_line.rstrip("\r\n") if next_line is not None else None,
        next_dates=next_dates,
        skipped_occurrences=skipped,
    )
