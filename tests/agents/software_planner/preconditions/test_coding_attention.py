"""coding_attention: the scan that wakes Elephant when the coding graph needs a person.

Each case writes made-up rows to a coding.db of its own (the repo is public, so
nothing here comes from a real project) and points the scan at it.
"""
import os
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

from core.scheduler.preconditions import PreconditionError, build_precondition
from core.scheduler.spec import Findings, Problems, ScheduleContext
from core.storage.coding_store import TIME_FORMAT, CodingStore, parse_utc
from agents.software_planner.preconditions.coding_attention import CodingAttention

SLUG = "example/recipe-box"
HOUR = 3600
NOW_TEXT = "2026-11-18T12:00:00Z"
NOW = parse_utc(NOW_TEXT).timestamp()


def hours_ago(hours: float) -> str:
    """A coding.db time, `hours` before NOW."""
    return (parse_utc(NOW_TEXT) - timedelta(hours=hours)).strftime(TIME_FORMAT)


class TestDeclaration(unittest.TestCase):

    def test_software_planner_declares_it_by_type(self):
        self.assertIsInstance(build_precondition({"type": "coding_attention"}, agent_id="software-planner"),
                              CodingAttention)

    def test_other_agents_cannot(self):
        with self.assertRaises(PreconditionError):
            build_precondition({"type": "coding_attention"}, agent_id="goal-setter")


class TestScan(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        environ = patch.dict(os.environ, {"CODING_DB_PATH": os.path.join(tmp.name, "coding.db")})
        environ.start()
        self.addCleanup(environ.stop)
        ticking = patch("graphs.coding.utils.host.tick_enabled", return_value=(True, ""))
        ticking.start()
        self.addCleanup(ticking.stop)
        self.store = CodingStore()
        self.scan = build_precondition({"type": "coding_attention"}, agent_id="software-planner")

    def evaluate(self, last_success_at=None):
        return self.scan.evaluate(ScheduleContext(
            schedule_id="software-planner:coding-queue-triage", agent_id="software-planner",
            now=NOW, last_success_at=last_success_at,
        ))

    def failing_tick(self, hours, slug=SLUG):
        self.store.add_project(slug, "someone")
        self.store.record_error(slug, f"{slug.split('/')[1]}: the tick failed: no token", now=hours_ago(hours))

    def test_a_failing_tick_wakes_elephant_with_its_findings(self):
        self.failing_tick(hours=2)

        decision = self.evaluate()

        self.assertTrue(decision.has_work)
        self.assertEqual(decision.reason, "1 new: example/recipe-box tick_failed")
        self.assertIsInstance(decision.detail, Findings)
        self.assertEqual((decision.detail.source, decision.detail.issues), ("coding_attention", ()))
        self.assertIn("1. example/recipe-box · tick_failed\n   its tick fails, since 2 h ago:", decision.detail.text)

    def test_what_the_last_successful_check_saw_doesnt_wake_him_again(self):
        self.failing_tick(hours=2)

        decision = self.evaluate(last_success_at=NOW - HOUR)

        self.assertFalse(decision.has_work)
        self.assertEqual(decision.reason, "nothing new in coding.db (1 still open)")

    def test_new_items_come_with_the_still_open_ones(self):
        self.failing_tick(hours=5)
        self.store.save_pr(SLUG, 7, status="needs_human", title="Search the recipes", last_reported="needs-human",
                           now=hours_ago(0.2))

        decision = self.evaluate(last_success_at=NOW - HOUR)

        self.assertEqual(decision.reason, "1 new: example/recipe-box#7 needs_human")
        self.assertIn("Still open from before (1):\n- example/recipe-box · tick_failed · 5 h ago:",
                      decision.detail.text)

    def test_a_refused_merge_wakes_him(self):
        self.store.save_pr(SLUG, 6, title="Show the list", url=f"https://github.com/{SLUG}/pull/6",
                           last_reported="merge-failed:abc1234", now=hours_ago(0.5))

        decision = self.evaluate(last_success_at=NOW - HOUR)

        self.assertEqual(decision.reason, "1 new: example/recipe-box#6 merge_refused")
        self.assertIn(f"PR: https://github.com/{SLUG}/pull/6", decision.detail.text)

    def test_a_failed_deployment_wakes_him_until_a_later_merge_deploys(self):
        self.store.add_deployment(SLUG, "a" * 40, pr=6, now=hours_ago(3))
        self.store.finish_deployment(SLUG, "a" * 40, "failed", detail="the Pages build failed", now=hours_ago(2))
        self.assertEqual(self.evaluate().reason, "1 new: example/recipe-box#6 deploy_failed")

        self.store.add_deployment(SLUG, "b" * 40, pr=7, now=hours_ago(1))

        self.assertEqual(self.evaluate().reason, "nothing in coding.db needs a person")

    def test_prs_waiting_for_ci_or_a_review_skip(self):
        self.store.add_project(SLUG, "someone")
        self.store.save_pr(SLUG, 6, ci_state="green", last_reported="waiting:abc1234")

        decision = self.evaluate()

        self.assertFalse(decision.has_work)
        self.assertEqual(decision.reason, "nothing in coding.db needs a person")

    def test_no_coding_db_skips_and_creates_none(self):
        decision = self.evaluate()

        self.assertEqual((decision.has_work, decision.reason), (False, "no coding.db on this host"))
        self.assertFalse(self.store.exists())

    def test_a_host_that_doesnt_tick_skips(self):
        self.failing_tick(hours=2)
        with patch("graphs.coding.utils.host.tick_enabled",
                   return_value=(False, "Ticking is paused on this host (handed off).")):
            decision = self.evaluate()

        self.assertFalse(decision.has_work)
        self.assertEqual(decision.reason,
                         "this host doesn't tick the coding projects: Ticking is paused on this host (handed off).")

    def test_a_coding_db_that_cant_be_read_is_posted(self):
        with open(self.store.path, "w", encoding="utf-8") as f:
            f.write("not a database")

        decision = self.evaluate()

        self.assertFalse(decision.has_work)
        self.assertIsInstance(decision.detail, Problems)
        [issue] = decision.detail.issues
        self.assertIn("the check failed", issue)


if __name__ == "__main__":
    unittest.main()
