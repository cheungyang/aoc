import unittest
import tempfile
import os
import shutil
import json

from tools.task_query import task_query
from tests.helpers import execution_context
from core.storage.tasks import TasksStore
from core.config.settings import Config


def use_tasks_db(case: unittest.TestCase, path: str) -> None:
    """Points the config's tasks_db_path, where the tool's TasksStore() looks, at `path` for one test."""
    config = Config()
    config.tasks_db_path = path
    case.addCleanup(setattr, config, "tasks_db_path", None)


class TestTaskQueryTool(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_tasks.db")
        
        # Populate test database
        store = TasksStore(self.db_path)
        store.init()
        tasks = [
            {
                "id": "tt_001",
                "title": "Adopt MCP tools in LangGraph",
                "raw_title": "Adopt MCP tools in LangGraph #p/aoc 🔺 📅 2026-08-25",
                "status": "todo",
                "priority": "🔺",
                "priority_rank": 1,
                "tags": ["p/aoc", "a/code"],
                "scheduled_date": "2026-08-20",
                "due_date": "2026-08-25",
                "completed_date": None,
                "dropped_date": None,
                "created_date": "2026-08-01",
                "source": "vault/projects/AOC.md",
                "source_type": "vault",
                "line_number": 15,
                "raw_line": "- [ ] Adopt MCP tools in LangGraph #p/aoc 🔺 📅 2026-08-25 %% aoc_id tt_001 %%"
            },
            {
                "id": "tt_002",
                "title": "Review team newsletter",
                "raw_title": "Review team newsletter 🔽",
                "status": "completed",
                "priority": "🔽",
                "priority_rank": 4,
                "tags": ["p/team"],
                "scheduled_date": None,
                "due_date": None,
                "completed_date": "2026-08-05",
                "dropped_date": None,
                "created_date": None,
                "source": "ticktick/Inbox.md",
                "source_type": "ticktick",
                "line_number": 8,
                "raw_line": "- [x] Review team newsletter 🔽 ✅ 2026-08-05"
            },
            {
                "id": "tt_003",
                "title": "Draft Q4 architecture doc",
                "raw_title": "Draft Q4 architecture doc #p/aoc ⏫ 🛫 2026-08-18",
                "status": "in_progress",
                "priority": "⏫",
                "priority_rank": 2,
                "tags": ["p/aoc"],
                "start_date": "2026-08-18",
                "scheduled_date": None,
                "due_date": None,
                "completed_date": None,
                "dropped_date": None,
                "created_date": None,
                "recurrence": None,
                "source": "vault/projects/AOC.md",
                "source_type": "vault",
                "line_number": 20,
                "raw_line": "- [/] Draft Q4 architecture doc #p/aoc ⏫ 🛫 2026-08-18 %% aoc_id tt_003 %%"
            }
        ]
        store.upsert_tasks(tasks)
        use_tasks_db(self, self.db_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir)

    def test_search_action(self):
        with execution_context(agent_id="day-planner"):
            # Default search ('open') returns both todo and in_progress
            res_open = task_query.func(action="search")
            self.assertIn("tt_001", res_open)
            self.assertIn("tt_003", res_open)
            self.assertNotIn("tt_002", res_open)

            # Search strictly todo tasks
            res = task_query.func(action="search", status="todo")
            self.assertIn("tt_001", res)
            self.assertNotIn("tt_003", res)
            self.assertNotIn("tt_002", res)

            # Search strictly in_progress tasks
            res_wip = task_query.func(action="search", status="in_progress")
            self.assertIn("tt_003", res_wip)
            self.assertNotIn("tt_001", res_wip)

            # Search by tag
            res_tag = task_query.func(action="search", status="all", tags=["p/team"])
            self.assertIn("tt_002", res_tag)
            self.assertNotIn("tt_001", res_tag)

            # Search by keyword
            res_query = task_query.func(action="search", status="all", query="MCP")
            self.assertIn("tt_001", res_query)
            self.assertNotIn("content_hash", res_query)
            self.assertNotIn("raw_line", res_query)

            # Full non-compact search
            res_full = task_query.func(action="search", status="all", query="MCP", compact=False)
            self.assertIn("content_hash", res_full)
            self.assertIn("raw_line", res_full)

    def test_get_action(self):
        with execution_context(agent_id="day-planner"):
            res = task_query.func(action="get", task_id="tt_001")
            self.assertIn("Adopt MCP tools in LangGraph", res)
            self.assertIn("vault/projects/AOC.md", res)

            # Invalid ID
            res_inv = task_query.func(action="get", task_id="nonexistent")
            self.assertIn("Error: Task not found with ID 'nonexistent'", res_inv)

    def test_stats_action(self):
        with execution_context(agent_id="day-planner"):
            res = task_query.func(action="stats")
        self.assertIn('"total_tasks": 3', res)

    def test_sql_action(self):
        with execution_context(agent_id="day-planner"):
            # Valid SELECT
            res = task_query.func(action="sql", sql="SELECT title FROM tasks WHERE id='tt_001'")
            self.assertIn("Adopt MCP tools in LangGraph", res)

            # Rejected mutation
            res_mut = task_query.func(action="sql", sql="DELETE FROM tasks")
            self.assertIn("Error: Only read-only SELECT queries are permitted.", res_mut)

    def test_missing_execution_context(self):
        # No ambient ExecutionContext: the tool cannot derive an identity and must refuse.
        res = task_query.func(action="search")
        self.assertIn("no active execution context", res)


class TestTaskQueryCap(unittest.TestCase):
    """A capped result says how many rows it left out.

    Regression: results were cut to `limit` (default 10, though the docstring
    said 50) with nothing to say so. check_recurring_chores read 10 of 60
    completion records as the whole history and computed its windows from them.
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp_dir)
        self.db_path = os.path.join(self.temp_dir, "test_tasks.db")
        store = TasksStore(self.db_path)
        store.init()
        store.upsert_tasks([
            {
                "id": f"tt_{i:03d}", "title": f"Chore {i}", "raw_title": f"Chore {i} 🔁 every week",
                "status": "todo", "priority": None, "priority_rank": 3, "tags": [],
                "scheduled_date": None, "due_date": f"2026-10-{i:02d}", "completed_date": None,
                "dropped_date": None, "created_date": None, "source": "ticktick/Inbox.md",
                "source_type": "ticktick", "line_number": i, "raw_line": f"- [ ] Chore {i}",
            }
            for i in range(1, 13)
        ])
        use_tasks_db(self, self.db_path)

    def run_query(self, **kwargs):
        with execution_context(agent_id="day-planner"):
            res = task_query.func(**kwargs)
        return json.loads(res.split("<payload>")[1].split("</payload>")[0])

    def test_default_search_shows_ten_and_counts_the_rest(self):
        payload = self.run_query(action="search")
        self.assertEqual(payload["count"], 10)
        self.assertEqual(len(payload["tasks"]), 10)
        self.assertEqual(payload["note"], "2 more rows not shown; raise 'limit' or narrow the query.")

    def test_sql_is_capped_too_and_says_so(self):
        payload = self.run_query(action="sql", sql="SELECT id FROM tasks ORDER BY id", limit=5)
        self.assertEqual([r["id"] for r in payload["rows"]], [f"tt_{i:03d}" for i in range(1, 6)])
        self.assertEqual(payload["note"], "7 more rows not shown; raise 'limit' or narrow the query.")

    def test_a_query_that_fits_has_no_note(self):
        payload = self.run_query(action="sql", sql="SELECT id FROM tasks LIMIT 3", limit=3)
        self.assertEqual(payload["count"], 3)
        self.assertNotIn("note", payload)
        payload = self.run_query(action="search", limit=50)
        self.assertEqual(payload["count"], 12)
        self.assertNotIn("note", payload)

    def test_counting_tolerates_semicolons_and_trailing_comments(self):
        for sql in ("SELECT id FROM tasks;", "SELECT id FROM tasks -- every chore"):
            payload = self.run_query(action="sql", sql=sql, limit=11)
            self.assertEqual(payload["note"], "1 more row not shown; raise 'limit' or narrow the query.", sql)

    def test_an_uncountable_overflow_still_says_rows_were_cut(self):
        from tools.task_query import _capped_payload, _count_rows

        store = TasksStore(self.db_path)
        with store.connect() as conn:
            self.assertIsNone(_count_rows(store, conn, "SELECT nope FROM nowhere"))
        payload = json.loads(_capped_payload("rows", [{"id": 1}], None))
        self.assertEqual(payload["note"], "More rows not shown; raise 'limit' or narrow the query.")
        self.assertEqual(list(payload), ["count", "note", "rows"])


if __name__ == "__main__":
    unittest.main()
