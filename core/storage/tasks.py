"""tasks.db: the task cache core/knowledge/tasks/sync.py rebuilds from the vault.

TasksStore holds every statement on its table: the hash-diff upsert and the
prune the sync runs, and the reads task_query and goal-setter make. The schema
(schemas/tasks.sql, plus tasks_fts.sql where SQLite has FTS5) is created by
`init()` only, never on connect: the scheduler's preconditions and their tests
open tables built by someone else.
"""
import hashlib
import json
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core.storage.base import Store, load_schema
from core.storage.util import decode_json
from core.config.settings import Config

OPEN_STATUSES = ("todo", "in_progress")
VALID_STATUSES = ("todo", "in_progress", "completed", "dropped")

_OLD_INDEXES = (
    "idx_tasks_status",
    "idx_tasks_priority_rank",
    "idx_tasks_start_date",
    "idx_tasks_due_date",
    "idx_tasks_scheduled_date",
    "idx_tasks_source",
    "idx_tasks_updated_date",
)


def compute_content_hash(task: Dict[str, Any]) -> str:
    """Computes a hash of the task's semantic fields to detect changes."""
    tags_str = json.dumps(sorted(task.get("tags") or []))
    raw_str = "|".join([
        str(task.get("title", "")),
        str(task.get("status", "")),
        str(task.get("priority", "")),
        str(task.get("priority_rank", 99)),
        tags_str,
        str(task.get("start_date", "")),
        str(task.get("scheduled_date", "")),
        str(task.get("due_date", "")),
        str(task.get("completed_date", "")),
        str(task.get("dropped_date", "")),
        str(task.get("recurrence", "")),
        str(task.get("source", "")),
        str(task.get("line_number", 0)),
    ])
    return hashlib.md5(raw_str.encode("utf-8")).hexdigest()


def _sql_statements(ddl: str) -> List[str]:
    """Splits a simple DDL schema file into individual executable statements."""
    lines = [line for line in ddl.splitlines() if not line.strip().startswith("--")]
    return [stmt.strip() for stmt in "\n".join(lines).split(";") if stmt.strip()]


class TasksStore(Store):
    """tasks.db, at `Config().tasks_db_path` unless a path is given.

    Each method opens its own connection unless `conn=` is given: a
    `connect()` block to share its transaction, or a `read_only()` one to read.
    """

    schema = ("tasks",)
    optional_schema = ("tasks_fts",)
    init_on_connect = False

    def default_path(self) -> str:
        return Config().tasks_db_path

    def _create(self, conn: sqlite3.Connection, **identifiers: str) -> None:
        """Creates the schema, migrating an older `tasks` table in place if needed.

        SQLite cannot modify a CHECK constraint via ALTER TABLE, so an existing
        table lacking `start_date`, `recurrence`, or `'in_progress'` in its status
        constraint is rebuilt in one transaction while preserving existing rows.
        """
        migrated = self._migrate_tasks_table(conn)
        super()._create(conn, **identifiers)
        if migrated:
            has_fts = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks_fts'"
            ).fetchone()
            if has_fts:
                conn.execute("INSERT INTO tasks_fts(tasks_fts) VALUES('rebuild')")

    def _migrate_tasks_table(self, conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone()
        if row is None:
            return False

        ddl = row[0] or ""
        old_cols = [r[1] for r in conn.execute("PRAGMA table_info(tasks)")]
        needs_migration = (
            "start_date" not in old_cols
            or "recurrence" not in old_cols
            or "'in_progress'" not in ddl
        )
        if not needs_migration:
            return False

        for trigger in ("tasks_ai", "tasks_ad", "tasks_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        conn.execute("DROP TABLE IF EXISTS tasks_fts")
        for idx in _OLD_INDEXES:
            conn.execute(f"DROP INDEX IF EXISTS {idx}")

        conn.execute("ALTER TABLE tasks RENAME TO _tasks_migration_old")
        for stmt in _sql_statements(load_schema("tasks")):
            conn.execute(stmt)

        new_cols = [r[1] for r in conn.execute("PRAGMA table_info(tasks)")]
        common = [c for c in new_cols if c in old_cols]
        col_list = ", ".join(common)
        conn.execute(f"INSERT INTO tasks ({col_list}) SELECT {col_list} FROM _tasks_migration_old")
        conn.execute("DROP TABLE _tasks_migration_old")
        return True

    def upsert_tasks(self, tasks: List[Dict[str, Any]], *,
                     conn: Optional[sqlite3.Connection] = None) -> Dict[str, int]:
        """
        Inserts new tasks and updates modified tasks.
        Returns stats dict: {'inserted': int, 'updated': int, 'unchanged': int}.
        """
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self.connect(conn) as c:
            # Fetch existing hashes
            rows = self.select("tasks", columns=("id", "content_hash"), conn=c)
            existing = {row["id"]: row["content_hash"] for row in rows}

            inserted_count = 0
            updated_count = 0
            unchanged_count = 0

            insert_rows = []
            update_rows = []
            seen_in_batch = set()

            for t in tasks:
                tid = t["id"]
                if tid in seen_in_batch:
                    continue
                seen_in_batch.add(tid)

                c_hash = compute_content_hash(t)
                tags_json = json.dumps(t.get("tags") or [])

                row_tuple = (
                    t["title"],
                    t.get("raw_title", ""),
                    t["status"],
                    t.get("priority"),
                    t.get("priority_rank", 99),
                    tags_json,
                    t.get("start_date"),
                    t.get("scheduled_date"),
                    t.get("due_date"),
                    t.get("completed_date"),
                    t.get("dropped_date"),
                    t.get("created_date"),
                    t.get("recurrence"),
                    t["source"],
                    t["source_type"],
                    t["line_number"],
                    t.get("raw_line", ""),
                    c_hash,
                    now_iso,
                    tid
                )

                if tid not in existing:
                    # Insert
                    insert_rows.append((
                        tid,
                        t["title"],
                        t.get("raw_title", ""),
                        t["status"],
                        t.get("priority"),
                        t.get("priority_rank", 99),
                        tags_json,
                        t.get("start_date"),
                        t.get("scheduled_date"),
                        t.get("due_date"),
                        t.get("completed_date"),
                        t.get("dropped_date"),
                        t.get("created_date"),
                        t.get("recurrence"),
                        t["source"],
                        t["source_type"],
                        t["line_number"],
                        t.get("raw_line", ""),
                        c_hash,
                        now_iso
                    ))
                    inserted_count += 1
                elif existing[tid] != c_hash:
                    # Update
                    update_rows.append(row_tuple)
                    updated_count += 1
                else:
                    unchanged_count += 1

            if insert_rows:
                c.executemany("""
                INSERT INTO tasks (
                    id, title, raw_title, status, priority, priority_rank, tags,
                    start_date, scheduled_date, due_date, completed_date, dropped_date, created_date,
                    recurrence, source, source_type, line_number, raw_line, content_hash, updated_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, insert_rows)

            if update_rows:
                c.executemany("""
                UPDATE tasks SET
                    title = ?,
                    raw_title = ?,
                    status = ?,
                    priority = ?,
                    priority_rank = ?,
                    tags = ?,
                    start_date = ?,
                    scheduled_date = ?,
                    due_date = ?,
                    completed_date = ?,
                    dropped_date = ?,
                    created_date = ?,
                    recurrence = ?,
                    source = ?,
                    source_type = ?,
                    line_number = ?,
                    raw_line = ?,
                    content_hash = ?,
                    updated_date = ?
                WHERE id = ?
                """, update_rows)

        return {
            "inserted": inserted_count,
            "updated": updated_count,
            "unchanged": unchanged_count,
            "total_scanned": len(tasks)
        }

    def prune_deleted(self, current_task_ids: List[str], *,
                      conn: Optional[sqlite3.Connection] = None) -> int:
        """
        Deletes records from SQLite whose IDs were not found in the latest scan.
        """
        with self.connect(conn) as c:
            db_ids = {row["id"] for row in self.select("tasks", columns=("id",), conn=c)}
            current_set = set(current_task_ids)

            to_delete = db_ids - current_set
            if to_delete:
                c.executemany("DELETE FROM tasks WHERE id = ?", [(tid,) for tid in to_delete])
        return len(to_delete)

    def prune_file(self, source: str, current_task_ids: List[str], *,
                   conn: Optional[sqlite3.Connection] = None) -> int:
        """Deletes records belonging to `source` whose IDs are not in `current_task_ids`."""
        with self.connect(conn) as c:
            db_ids = {
                row["id"]
                for row in self.select("tasks", {"source": source}, columns=("id",), conn=c)
            }
            to_delete = db_ids - set(current_task_ids)
            if to_delete:
                c.executemany(
                    "DELETE FROM tasks WHERE source = ? AND id = ?",
                    [(source, tid) for tid in to_delete],
                )
        return len(to_delete)

    def search(
        self,
        status: Optional[str] = "open",
        tags: Optional[List[str]] = None,
        priority: Optional[str] = None,
        min_priority: Optional[str] = None,
        due_before: Optional[str] = None,
        due_after: Optional[str] = None,
        scheduled_date: Optional[str] = None,
        scheduled_before: Optional[str] = None,
        scheduled_after: Optional[str] = None,
        source: Optional[str] = None,
        search_term: Optional[str] = None,
        order_by: str = "priority_rank ASC, due_date ASC, scheduled_date ASC",
        limit: int = 10,
        compact: bool = True,
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> List[Dict[str, Any]]:
        """
        Flexible query method to filter tasks with rich conditions.
        `status` accepts 'open' ('todo' + 'in_progress'), 'todo', 'in_progress', 'completed', 'dropped', or 'all'.
        When compact=True (default), returns essential task fields.
        """
        where_clauses = []
        params = []

        if status and status.lower() != "all":
            s = status.lower()
            if s == "open":
                where_clauses.append("status IN ('todo', 'in_progress')")
            else:
                where_clauses.append("status = ?")
                params.append(s)

        if priority:
            where_clauses.append("priority = ?")
            params.append(priority)

        # Imported here: core/knowledge imports this module, so it can't import core/knowledge on load.
        from core.knowledge.tasks.parser import PRIORITY_MAP
        if min_priority and min_priority in PRIORITY_MAP:
            max_rank = PRIORITY_MAP[min_priority]
            where_clauses.append("priority_rank <= ?")
            params.append(max_rank)

        if due_before:
            where_clauses.append("due_date IS NOT NULL AND due_date <= ?")
            params.append(due_before)

        if due_after:
            where_clauses.append("due_date IS NOT NULL AND due_date >= ?")
            params.append(due_after)

        if scheduled_date:
            where_clauses.append("scheduled_date = ?")
            params.append(scheduled_date)

        if scheduled_before:
            where_clauses.append("scheduled_date IS NOT NULL AND scheduled_date <= ?")
            params.append(scheduled_before)

        if scheduled_after:
            where_clauses.append("scheduled_date IS NOT NULL AND scheduled_date >= ?")
            params.append(scheduled_after)

        if source:
            where_clauses.append("source LIKE ?")
            params.append(f"%{source}%")

        if tags:
            for tag in tags:
                clean_t = tag.lstrip("#")
                where_clauses.append("tags LIKE ?")
                params.append(f"%\"{clean_t}\"%")

        if search_term:
            where_clauses.append("(title LIKE ? OR tags LIKE ? OR source LIKE ?)")
            term_param = f"%{search_term}%"
            params.extend([term_param, term_param, term_param])

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        # Sanitize order_by
        allowed_order_fields = [
            "priority_rank ASC", "priority_rank DESC",
            "due_date ASC", "due_date DESC",
            "scheduled_date ASC", "scheduled_date DESC",
            "updated_date ASC", "updated_date DESC",
            "title ASC", "title DESC",
            "priority_rank ASC, due_date ASC, scheduled_date ASC"
        ]
        if order_by not in allowed_order_fields:
            order_by = "priority_rank ASC, due_date ASC, scheduled_date ASC"

        sql = f"SELECT * FROM tasks {where_sql} ORDER BY {order_by} LIMIT ?"
        params.append(limit)

        rows = self.query(sql, params, conn=conn)
        results = []
        for r in rows:
            d = decode_json(dict(r), ("tags",))

            if compact:
                results.append({
                    "id": d.get("id"),
                    "title": d.get("title"),
                    "status": d.get("status"),
                    "priority": d.get("priority"),
                    "start_date": d.get("start_date"),
                    "due_date": d.get("due_date"),
                    "scheduled_date": d.get("scheduled_date"),
                    "recurrence": d.get("recurrence"),
                    "tags": d.get("tags"),
                    "source": d.get("source"),
                })
            else:
                results.append(d)
        return results

    def get_task(self, task_id: str, *, conn: Optional[sqlite3.Connection] = None) -> Optional[Dict[str, Any]]:
        """Retrieves a single task by ID."""
        row = self.select_one("tasks", {"id": task_id}, conn=conn)
        return decode_json(dict(row), ("tags",)) if row else None

    def stats(self, *, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
        """Returns summary metrics on tasks."""
        today_str = datetime.now().strftime("%Y-%m-%d")

        with self.connect(conn) as c:
            rows = self.query("SELECT status, count(*) as count FROM tasks GROUP BY status", conn=c)
            status_counts = {row["status"]: row["count"] for row in rows}

            rows = self.query("SELECT priority, count(*) as count FROM tasks "
                              "WHERE status IN ('todo', 'in_progress') AND priority IS NOT NULL GROUP BY priority",
                              conn=c)
            priority_counts = {row["priority"]: row["count"] for row in rows}

            overdue_count = self.query(
                "SELECT count(*) as count FROM tasks WHERE status IN ('todo', 'in_progress') AND due_date < ?",
                (today_str,), conn=c,
            )[0]["count"]
            today_scheduled_count = self.query(
                "SELECT count(*) as count FROM tasks WHERE status IN ('todo', 'in_progress') AND scheduled_date = ?",
                (today_str,), conn=c,
            )[0]["count"]
            today_due_count = self.query(
                "SELECT count(*) as count FROM tasks WHERE status IN ('todo', 'in_progress') AND due_date = ?",
                (today_str,), conn=c,
            )[0]["count"]

        return {
            "total_tasks": sum(status_counts.values()),
            "status": status_counts,
            "priority_todo": priority_counts,
            "overdue_todo": overdue_count,
            "today_scheduled": today_scheduled_count,
            "today_due": today_due_count,
        }

    def read_sql(self, sql: str, limit: int = 50, *,
                 conn: Optional[sqlite3.Connection] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """
        Executes a read-only SQL query against tasks.db safely.
        Rejects any non-SELECT statements.
        """
        clean_sql = sql.strip()
        if not clean_sql.upper().startswith("SELECT"):
            return [], "Error: Only read-only SELECT queries are permitted."

        with self.connect(conn) as c:
            cursor = c.cursor()
            try:
                cursor.execute(clean_sql)
                rows = cursor.fetchmany(limit)
                results = [dict(r) for r in rows]
                return results, None
            except Exception as e:
                return [], str(e)
