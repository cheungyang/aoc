import os
import shutil
import tempfile
import unittest
from datetime import date

from core.knowledge.tasks.recurrence import UnsupportedRecurrenceError
from core.knowledge.tasks.sync import sync_tasks
from core.knowledge.tasks.update import (
    InvalidTaskDateError,
    InvalidTaskPathError,
    InvalidTaskStatusError,
    TaskLocateError,
    TaskNotFoundError,
    rewrite_task_line,
    update_task_status,
)
from core.storage.tasks import TasksStore

TODAY = date(2026, 11, 30)


class TestRewriteTaskLine(unittest.TestCase):

    def test_status_transitions_vault_aoc_id(self):
        base = "- [ ] Ship feature #p/aoc ⏫ 📅 2026-12-01 %% aoc_id abc123456789 %%\n"

        # todo -> in_progress
        wip, old, changed = rewrite_task_line(base, "in_progress", TODAY)
        self.assertEqual((old, changed), ("todo", True))
        self.assertEqual(wip, "- [/] Ship feature #p/aoc ⏫ 📅 2026-12-01 %% aoc_id abc123456789 %%\n")

        # in_progress -> completed
        done, old, changed = rewrite_task_line(wip, "completed", TODAY)
        self.assertEqual((old, changed), ("in_progress", True))
        self.assertEqual(done, "- [x] Ship feature #p/aoc ⏫ 📅 2026-12-01 ✅ 2026-11-30 %% aoc_id abc123456789 %%\n")

        # completed -> dropped (swaps ✅ to ❌)
        dropped, old, changed = rewrite_task_line(done, "dropped", date(2026, 12, 1))
        self.assertEqual((old, changed), ("completed", True))
        self.assertEqual(dropped, "- [-] Ship feature #p/aoc ⏫ 📅 2026-12-01 ❌ 2026-12-01 %% aoc_id abc123456789 %%\n")

        # dropped -> todo (removes ❌)
        reopened, old, changed = rewrite_task_line(dropped, "todo", date(2026, 12, 2))
        self.assertEqual((old, changed), ("dropped", True))
        self.assertEqual(reopened, base)

    def test_preserves_bullet_indentation_and_crlf(self):
        line = "  * [ ] Nested bullet #p/home %% aoc_id a1b2c3d4e5f6 %%\r\n"
        done, _, changed = rewrite_task_line(line, "completed", TODAY)
        self.assertTrue(changed)
        self.assertEqual(done, "  * [x] Nested bullet #p/home ✅ 2026-11-30 %% aoc_id a1b2c3d4e5f6 %%\r\n")

    def test_ticktick_places_closed_date_after_ticktick_id(self):
        line = "- [ ] Review PRD  [link](https://ticktick.com/webapp/#p/1/tasks/6a84c55e8f0848d41ab375d0) #ticktick %%[ticktick_id:: 6a84c55e8f0848d41ab375d0]%% ⏫\n"
        done, _, changed = rewrite_task_line(line, "completed", TODAY)
        self.assertTrue(changed)
        self.assertEqual(
            done,
            "- [x] Review PRD  [link](https://ticktick.com/webapp/#p/1/tasks/6a84c55e8f0848d41ab375d0) #ticktick %%[ticktick_id:: 6a84c55e8f0848d41ab375d0]%% ⏫ ✅ 2026-11-30\n",
        )
        # Reopening removes ✅ cleanly while preserving the two spaces before [link]
        reopened, _, _ = rewrite_task_line(done, "todo", TODAY)
        self.assertEqual(reopened, line)

    def test_removes_date_previously_placed_after_aoc_id(self):
        line = "- [x] Uber credit ⏫ 🔁 every month 📅 2026-08-25 %% aoc_id 32bd92be693f %% ✅ 2026-08-14\n"
        reopened, _, changed = rewrite_task_line(line, "todo", TODAY)
        self.assertTrue(changed)
        self.assertEqual(reopened, "- [ ] Uber credit ⏫ 🔁 every month 📅 2026-08-25 %% aoc_id 32bd92be693f %%\n")

    def test_no_change_returns_changed_false(self):
        line = "- [x] Already done ✅ 2026-11-01 %% aoc_id abc123456789 %%\n"
        same, old, changed = rewrite_task_line(line, "completed", TODAY)
        self.assertEqual((same, old, changed), (line, "completed", False))


class TestUpdateTaskStatusFiles(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.pkm = os.path.join(self.tmp, "pkm")
        self.db_path = os.path.join(self.pkm, "tasks.db")
        os.makedirs(os.path.join(self.pkm, "vault", "projects"), exist_ok=True)
        os.makedirs(os.path.join(self.pkm, "vault", "pages"), exist_ok=True)
        os.makedirs(os.path.join(self.pkm, "ticktick", "backup"), exist_ok=True)

    def _write(self, rel_path: str, text: str) -> str:
        full = os.path.join(self.pkm, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
        return full

    def _read(self, rel_path: str) -> str:
        with open(os.path.join(self.pkm, rel_path), "r", encoding="utf-8") as f:
            return f.read()

    def _sync(self):
        sync_tasks(pkm_dir=self.pkm, db_path=self.db_path)

    def test_complete_recurring_task_inserts_next_above_and_reindexes(self):
        rel = "vault/pages/Credits.md"
        self._write(rel, (
            "# Credits\n"
            "- [ ] $75 lululemon credit #p/money ⏫ 🔁 every 3 months ➕ 2026-02-23 🛫 2026-04-01 📅 2026-06-25 %% aoc_id lulu00000001 %%\n"
            "  - keep subnote under completed task\n"
            "- [ ] Follow-up task %% aoc_id after0000001 %%\n"
        ))
        self._sync()

        res = update_task_status(
            "lulu00000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=date(2026, 6, 30)
        )
        self.assertTrue(res.changed)
        self.assertEqual(res.line_number, 3)  # shifted down by 1
        self.assertIsNotNone(res.next_task_id)
        self.assertNotEqual(res.next_task_id, "lulu00000001")
        self.assertEqual(res.next_dates, {"start_date": "2026-07-02", "scheduled_date": None, "due_date": "2026-09-25"})
        self.assertEqual(res.skipped_occurrences, 0)

        lines = self._read(rel).splitlines()
        self.assertEqual(lines[0], "# Credits")
        self.assertEqual(
            lines[1],
            f"- [ ] $75 lululemon credit #p/money ⏫ 🔁 every 3 months ➕ 2026-06-30 🛫 2026-07-02 📅 2026-09-25 %% aoc_id {res.next_task_id} %%",
        )
        self.assertEqual(
            lines[2],
            "- [x] $75 lululemon credit #p/money ⏫ 🔁 every 3 months ➕ 2026-02-23 🛫 2026-04-01 📅 2026-06-25 ✅ 2026-06-30 %% aoc_id lulu00000001 %%",
        )
        self.assertEqual(lines[3], "  - keep subnote under completed task")

        # Verify tasks.db is immediately updated, including shifted line_number for tasks below
        store = TasksStore(self.db_path)
        closed = store.get_task("lulu00000001")
        self.assertEqual((closed["status"], closed["completed_date"], closed["line_number"]), ("completed", "2026-06-30", 3))
        nxt = store.get_task(res.next_task_id)
        self.assertEqual((nxt["status"], nxt["start_date"], nxt["due_date"], nxt["recurrence"], nxt["line_number"]),
                         ("todo", "2026-07-02", "2026-09-25", "every 3 months", 2))
        below = store.get_task("after0000001")
        self.assertEqual(below["line_number"], 5)

        # Idempotent retry: no second successor created
        res2 = update_task_status(
            "lulu00000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=date(2026, 6, 30)
        )
        self.assertFalse(res2.changed)
        self.assertIsNone(res2.next_task_line)
        self.assertEqual(len(self._read(rel).splitlines()), 5)

    def test_dropping_recurring_task_late_skips_missed_occurrences(self):
        rel = "vault/pages/Dunkin.md"
        self._write(rel, (
            "- [ ] $7 Dunkin monthly #p/money ⏫ 🔁 every month 🛫 2026-06-01 📅 2026-06-25 %% aoc_id dunk00000001 %%\n"
        ))
        self._sync()

        res = update_task_status(
            "dunk00000001", "dropped", pkm_dir=self.pkm, db_path=self.db_path, today=date(2026, 8, 3)
        )
        self.assertTrue(res.changed)
        self.assertEqual(res.skipped_occurrences, 1)
        self.assertEqual(res.next_dates, {"start_date": "2026-08-01", "scheduled_date": None, "due_date": "2026-08-25"})

        lines = self._read(rel).splitlines()
        self.assertTrue(lines[0].startswith("- [ ] $7 Dunkin monthly"))
        self.assertIn("🛫 2026-08-01 📅 2026-08-25", lines[0])
        self.assertIn("❌ 2026-08-03 %% aoc_id dunk00000001 %%", lines[1])

    def test_changing_completed_recurring_to_dropped_does_not_spawn_second_copy(self):
        rel = "vault/pages/Once.md"
        self._write(rel, "- [x] Stretch 🔁 every day 📅 2026-11-30 ✅ 2026-11-30 %% aoc_id once00000001 %%\n")
        self._sync()

        res = update_task_status("once00000001", "dropped", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        self.assertTrue(res.changed)
        self.assertIsNone(res.next_task_line)
        self.assertEqual(len(self._read(rel).splitlines()), 1)
        self.assertIn("[-] Stretch", self._read(rel))
        self.assertIn("❌ 2026-11-30", self._read(rel))
        self.assertNotIn("✅", self._read(rel))

    def test_recurring_last_line_without_trailing_newline(self):
        rel = "vault/pages/NoEol.md"
        self._write(rel, "- [ ] Book massage 🔁 every month 🛫 2027-01-01 🔽 %% aoc_id msg000000001 %%")
        self._sync()

        res = update_task_status("msg000000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        lines = self._read(rel).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("🛫 2027-02-01", lines[0])
        self.assertIn("✅ 2026-11-30", lines[1])

    def test_ticktick_task_update_and_no_orphan_rows(self):
        rel = "ticktick/Inbox.md"
        self._write(rel, (
            "# Inbox\n"
            "- [x] Legacy without id ✅ 2026-02-18\n"
            "- [ ] Pay cloud bill  [link](https://ticktick.com/webapp/#p/1/tasks/6afe96a4af6af90289ef06c0) #ticktick %%[ticktick_id:: 6afe96a4af6af90289ef06c0]%% ⏫\n"
        ))
        self._sync()
        store = TasksStore(self.db_path)
        self.assertEqual(len(store.search(status="all")), 2)

        res = update_task_status(
            "6afe96a4af6af90289ef06c0", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY
        )
        self.assertTrue(res.changed)
        self.assertEqual(res.source_type, "ticktick")
        content = self._read(rel)
        # Never inject aoc_id into ticktick files
        self.assertNotIn("aoc_id", content)
        self.assertIn("%%[ticktick_id:: 6afe96a4af6af90289ef06c0]%% ⏫ ✅ 2026-11-30", content)

        # Still exactly 2 rows in DB (no orphan from the ID-less legacy line)
        self.assertEqual(len(store.search(status="all")), 2)
        updated = store.get_task("6afe96a4af6af90289ef06c0")
        self.assertEqual((updated["status"], updated["completed_date"]), ("completed", "2026-11-30"))

    def test_ticktick_recurring_strips_ticktick_id_and_link_on_successor(self):
        rel = "ticktick/Work.md"
        self._write(rel, (
            "- [ ] Weekly report  [link](https://ticktick.com/webapp/#p/1/tasks/6afe96a4af6af90289ef06c1) #ticktick %%[ticktick_id:: 6afe96a4af6af90289ef06c1]%% 🔁 every week 📅 2026-11-30\n"
        ))
        self._sync()

        res = update_task_status(
            "6afe96a4af6af90289ef06c1", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY
        )
        lines = self._read(rel).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertNotIn("6afe96a4af6af90289ef06c1", lines[0])
        self.assertNotIn("[link](", lines[0])
        self.assertIn("#ticktick", lines[0])
        self.assertIn("📅 2026-12-07", lines[0])
        self.assertIn("%%[ticktick_id:: 6afe96a4af6af90289ef06c1]%%", lines[1])
        self.assertIn("✅ 2026-11-30", lines[1])

    def test_stale_line_number_still_locates_by_id(self):
        rel = "vault/projects/AOC.md"
        self._write(rel, "- [ ] Task one %% aoc_id stale0000001 %%\n")
        self._sync()
        # Insert lines above without re-syncing
        self._write(rel, "# Header\n\nExtra line\n- [ ] Task one %% aoc_id stale0000001 %%\n")

        res = update_task_status("stale0000001", "in_progress", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        self.assertTrue(res.changed)
        self.assertEqual(res.line_number, 4)
        self.assertIn("- [/] Task one", self._read(rel))
        self.assertEqual(TasksStore(self.db_path).get_task("stale0000001")["status"], "in_progress")

    def test_unsupported_recurrence_and_bad_date_fail_without_modifying_file(self):
        rel = "vault/projects/Bad.md"
        orig = (
            "- [ ] Weird rule 🔁 every month when done 📅 2026-11-30 %% aoc_id badrule00001 %%\n"
            "- [ ] Bad date 🔁 every month 📅 2026-02-30 %% aoc_id baddate00001 %%\n"
        )
        self._write(rel, orig)
        self._sync()

        with self.assertRaises(UnsupportedRecurrenceError):
            update_task_status("badrule00001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        with self.assertRaises(InvalidTaskDateError):
            update_task_status("baddate00001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        self.assertEqual(self._read(rel), orig)

    def test_error_conditions(self):
        rel = "vault/projects/Errors.md"
        self._write(rel, (
            "- [ ] First %% aoc_id dup000000001 %%\n"
            "- [ ] Second %% aoc_id dup000000001 %%\n"
            "- [ ] Gone %% aoc_id gone00000001 %%\n"
        ))
        self._sync()

        # Unknown ID
        with self.assertRaises(TaskNotFoundError):
            update_task_status("nope", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)

        # Invalid status
        with self.assertRaises(InvalidTaskStatusError):
            update_task_status("dup000000001", "archived", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)

        # Duplicate ID in file
        with self.assertRaises(TaskLocateError):
            update_task_status("dup000000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)

        # Missing from file (stale index)
        self._write(rel, "- [ ] First %% aoc_id dup000000001 %%\n")
        with self.assertRaises(TaskLocateError):
            update_task_status("gone00000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)

        # Path outside allowed roots / inside ticktick backup
        store = TasksStore(self.db_path)
        for bad_id, bad_src in (
            ("esc1", "../outside.md"),
            ("esc2", "agents/day-planner/RULES.md"),
            ("esc3", "ticktick/backup/Inbox.md"),
        ):
            store.upsert_tasks([{
                "id": bad_id, "title": "Bad", "status": "todo", "source": bad_src,
                "source_type": "vault", "line_number": 1, "raw_line": "- [ ] Bad",
            }])
            with self.assertRaises(InvalidTaskPathError):
                update_task_status(bad_id, "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)


    def test_scope_is_the_syncs_own(self):
        """task_update edits exactly the files the sync indexes (so the ones task_query sees):
        a folder is out of reach until it is one of the sync's folders, and then both cover it."""
        from unittest.mock import patch
        from core.knowledge.tasks import sync as sync_mod

        rel = "wiki/Notes.md"
        self._write(rel, "- [ ] Wiki task %% aoc_id wiki00000001 %%\n")
        self._sync()

        # Not one of the sync's folders: it isn't indexed, so there is nothing to update...
        with self.assertRaises(TaskNotFoundError):
            update_task_status("wiki00000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        # ...and a row that names the file anyway is refused.
        TasksStore(self.db_path).upsert_tasks([{
            "id": "wikirow00001", "title": "Wiki task", "status": "todo", "source": rel,
            "source_type": "vault", "line_number": 1, "raw_line": "- [ ] Wiki task",
        }])
        with self.assertRaises(InvalidTaskPathError):
            update_task_status("wikirow00001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        self.assertIn("- [ ] Wiki task", self._read(rel))

        # Once the sync covers the folder, so does the update, with no change to the tool.
        with patch.object(sync_mod, "TASK_ROOTS", sync_mod.TASK_ROOTS + (("wiki", "vault", ()),)):
            self._sync()
            res = update_task_status("wiki00000001", "completed", pkm_dir=self.pkm, db_path=self.db_path, today=TODAY)
        self.assertTrue(res.changed)
        self.assertIn("- [x] Wiki task ✅ 2026-11-30 %% aoc_id wiki00000001 %%", self._read(rel))


if __name__ == "__main__":
    unittest.main()
