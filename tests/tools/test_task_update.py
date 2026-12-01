import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from core.config.settings import Config
from core.knowledge.tasks.sync import sync_tasks
from core.loaders.tools_loader import ToolsLoader
from core.storage.tasks import TasksStore
from tests.helpers import execution_context
from tools import task_update as task_update_mod
from tools.task_update import task_update


def _extract_tag(xml_text: str, tag: str) -> str:
    return xml_text.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0].strip()


class TestTaskUpdateTool(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.pkm = os.path.join(self.tmp, "pkm")
        self.db_path = os.path.join(self.pkm, "tasks.db")
        os.makedirs(os.path.join(self.pkm, "vault", "projects"), exist_ok=True)
        os.makedirs(os.path.join(self.pkm, "vault", "journals", "fleeting"), exist_ok=True)
        os.makedirs(os.path.join(self.pkm, "ticktick"), exist_ok=True)

        self.proj_file = os.path.join(self.pkm, "vault", "projects", "AOC.md")
        with open(self.proj_file, "w", encoding="utf-8") as f:
            f.write(
                "# AOC\n"
                "- [ ] Ship task_update tool #p/aoc ⏫ 📅 2026-12-01 %% aoc_id aoc000000001 %%\n"
                "- [ ] Pay monthly bill #p/money 🔁 every month 📅 2026-11-15 %% aoc_id rec000000001 %%\n"
            )

        self.tt_file = os.path.join(self.pkm, "ticktick", "Work.md")
        with open(self.tt_file, "w", encoding="utf-8") as f:
            f.write(
                "# Work\n"
                "- [ ] Review roadmap  [link](https://ticktick.com/webapp/#p/1/tasks/6afe96a4af6af90289ef06c0) #ticktick %%[ticktick_id:: 6afe96a4af6af90289ef06c0]%% ⏫\n"
            )

        sync_tasks(pkm_dir=self.pkm, db_path=self.db_path)

        config = Config()
        config.pkm_dir = self.pkm
        config.tasks_db_path = self.db_path
        self.addCleanup(setattr, config, "pkm_dir", None)
        self.addCleanup(setattr, config, "tasks_db_path", None)
        ToolsLoader().clear_permissions_cache()
        self.addCleanup(ToolsLoader().clear_permissions_cache)

    def _patch_perms(self, perms_map):
        return patch.object(ToolsLoader, "_merge_tool_permissions", return_value=perms_map)

    def _patch_today(self, y=2026, m=11, d=30):
        return patch.object(task_update_mod, "get_local_now", return_value=datetime(y, m, d, 9, 0))

    def test_declares_read_and_write_actions_for_dryrun_and_lint(self):
        self.assertEqual(task_update_mod.READ_ACTIONS, ())
        self.assertEqual(task_update_mod.WRITE_ACTIONS, ("update",))

    def test_missing_execution_context_is_refused(self):
        res = task_update.func(task_id="aoc000000001", status="completed")
        self.assertIn("no active execution context", _extract_tag(res, "errors"))

    def test_agent_without_grant_is_refused(self):
        with self._patch_perms({"task_query": {}}), execution_context(agent_id="day-planner"):
            res = task_update.func(task_id="aoc000000001", status="completed")
        self.assertIn("does not have permission", _extract_tag(res, "errors"))

    def test_path_scoped_grant_allows_matching_and_refuses_other_paths(self):
        perms = {
            "task_update": {
                os.path.join(self.pkm, "vault", "projects"): ["update"],
            }
        }
        with self._patch_perms(perms), self._patch_today(), execution_context(agent_id="goal-setter"):
            # Allowed: vault/projects
            ok = task_update.func(task_id="aoc000000001", status="in_progress")
            self.assertEqual(_extract_tag(ok, "errors"), "None")
            payload = json.loads(_extract_tag(ok, "payload"))
            self.assertEqual((payload["old_status"], payload["new_status"], payload["changed"]), ("todo", "in_progress", True))

            # Refused: ticktick/Work.md is outside vault/projects
            denied = task_update.func(task_id="6afe96a4af6af90289ef06c0", status="completed")
            self.assertIn("does not have permission", _extract_tag(denied, "errors"))

        # Verify ticktick file was untouched
        with open(self.tt_file, encoding="utf-8") as f:
            self.assertIn("- [ ] Review roadmap", f.read())

    def test_updates_both_vault_recurring_and_ticktick_tasks(self):
        perms = {
            "task_update": {
                os.path.join(self.pkm, "vault"): ["update"],
                os.path.join(self.pkm, "ticktick"): ["update"],
            }
        }
        with self._patch_perms(perms), self._patch_today(), execution_context(agent_id="day-planner"):
            # Complete recurring vault task
            res = task_update.func(task_id="rec000000001", status="completed")
            self.assertEqual(_extract_tag(res, "errors"), "None")
            payload = json.loads(_extract_tag(res, "payload"))
            self.assertTrue(payload["changed"])
            self.assertEqual(payload["next_occurrence"]["dates"]["due_date"], "2026-12-15")
            new_id = payload["next_occurrence"]["id"]
            self.assertIsNotNone(TasksStore(self.db_path).get_task(new_id))

            # Complete TickTick task
            res_tt = task_update.func(task_id="6afe96a4af6af90289ef06c0", status="completed")
            self.assertEqual(_extract_tag(res_tt, "errors"), "None")
            tt_payload = json.loads(_extract_tag(res_tt, "payload"))
            self.assertEqual(tt_payload["source_type"], "ticktick")
            self.assertIn("✅ 2026-11-30", tt_payload["new_line"])

            # Repeating the same call is a safe no-op
            res_again = task_update.func(task_id="rec000000001", status="completed")
            self.assertEqual(_extract_tag(res_again, "errors"), "None")
            again_payload = json.loads(_extract_tag(res_again, "payload"))
            self.assertFalse(again_payload["changed"])
            self.assertNotIn("next_occurrence", again_payload)

    def test_a_bare_grant_needs_no_folders(self):
        """`"task_update": {}` in agent.json is enough: every task in the vault and TickTick can be updated."""
        with self._patch_perms({"task_update": {}}), self._patch_today(), execution_context(agent_id="day-planner"):
            vault = task_update.func(task_id="aoc000000001", status="completed")
            ticktick = task_update.func(task_id="6afe96a4af6af90289ef06c0", status="dropped")
        self.assertEqual(_extract_tag(vault, "errors"), "None")
        self.assertEqual(_extract_tag(ticktick, "errors"), "None")
        with open(self.proj_file, encoding="utf-8") as f:
            self.assertIn("- [x] Ship task_update tool", f.read())
        with open(self.tt_file, encoding="utf-8") as f:
            self.assertIn("- [-] Review roadmap", f.read())

    def test_unknown_task_id_returns_tool_error(self):
        with self._patch_perms({"task_update": {}}), execution_context(agent_id="day-planner"):
            res = task_update.func(task_id="does_not_exist", status="completed")
        self.assertIn("Task not found", _extract_tag(res, "errors"))


if __name__ == "__main__":
    unittest.main()
