"""What in coding.db needs Elephant, and how the findings say it.

Pure functions over coding.db's rows. Every case builds made-up rows in memory:
the repo is public, so nothing here comes from a real project.
"""
import unittest

from agents.software_planner.lib.coding_queue import (
    DEPLOY_FAILED,
    KINDS,
    MERGE_REFUSED,
    NEEDS_HUMAN,
    TICK_FAILED,
    Item,
    ago,
    attention_items,
    describe,
    findings,
    latest_deployments,
)
from core.storage.coding_store import parse_utc

SLUG = "example/recipe-box"
HOUR = 3600
T0 = "2026-11-18T10:00:00Z"
EPOCH = parse_utc(T0).timestamp()


def project(slug=SLUG, **fields):
    row = {"slug": slug, "enabled": 1, "last_error": None, "last_error_at": None}
    row.update(fields)
    return row


def pr(number=6, **fields):
    row = {"project": SLUG, "number": number, "status": "open", "last_reported": "", "reported_at": None,
           "updated_at": T0, "title": "Show the list", "url": f"https://github.com/{SLUG}/pull/{number}"}
    row.update(fields)
    return row


def deployment(sha="a" * 40, started_at=T0, **fields):
    row = {"project": SLUG, "sha": sha, "pr": 6, "status": "pending", "url": None, "started_at": started_at,
           "finished_at": None, "detail": None}
    row.update(fields)
    return row


def items(projects=(), prs=(), deployments=()):
    return attention_items(list(projects), list(prs), list(deployments))


class TestTickFailures(unittest.TestCase):

    def test_an_enabled_projects_last_error_is_a_tick_failure_since_it_was_noted(self):
        [item] = items([project(last_error="recipe-box: the tick failed: no token", last_error_at=T0)])
        self.assertEqual((item.kind, item.name, item.event_at), (TICK_FAILED, SLUG, EPOCH))
        self.assertEqual(item.message, "recipe-box: the tick failed: no token")

    def test_a_project_that_works_or_is_disabled_needs_nothing(self):
        self.assertEqual(items([project(), project("example/off", enabled=0, last_error="boom", last_error_at=T0)]),
                         [])

    def test_a_long_error_is_clipped(self):
        [item] = items([project(last_error="x" * 1000, last_error_at=T0)])
        self.assertEqual(len(item.message), 600)
        self.assertTrue(item.message.endswith("…"))


class TestPullRequests(unittest.TestCase):

    def test_a_pr_handed_to_a_person_needs_him_since_that_was_said(self):
        [item] = items(prs=[pr(7, status="needs_human", reported_at=T0, updated_at="2026-11-18T11:00:00Z")])
        self.assertEqual((item.kind, item.name, item.event_at), (NEEDS_HUMAN, f"{SLUG}#7", EPOCH))
        self.assertEqual((item.title, item.url), ("Show the list", f"https://github.com/{SLUG}/pull/7"))

    def test_an_open_pr_whose_merge_github_refused(self):
        [item] = items(prs=[pr(last_reported="merge-failed:abc1234", reported_at=T0)])
        self.assertEqual((item.kind, item.event_at), (MERGE_REFUSED, EPOCH))

    def test_a_refused_merge_that_went_through_later_needs_nothing(self):
        self.assertEqual(items(prs=[pr(status="merged", last_reported="merge-failed:abc1234")]), [])

    def test_without_a_reported_at_it_dates_from_its_last_write(self):
        [item] = items(prs=[pr(status="needs_human")])
        self.assertEqual(item.event_at, EPOCH)

    def test_prs_waiting_for_ci_or_a_review_need_nothing(self):
        for last_reported in ("", "waiting:abc1234", "red:abc1234", "changes:12", "missing:abc1234"):
            with self.subTest(last_reported=last_reported):
                self.assertEqual(items(prs=[pr(last_reported=last_reported)]), [])


class TestDeployments(unittest.TestCase):

    def test_a_failed_deployment_is_raised_with_why(self):
        [item] = items(deployments=[deployment(status="failed", finished_at=T0, detail="not live after 30 minutes")])
        self.assertEqual((item.kind, item.name, item.event_at, item.sha), (DEPLOY_FAILED, f"{SLUG}#6", EPOCH, "a" * 40))
        self.assertEqual(item.message, "not live after 30 minutes")

    def test_a_failure_without_a_detail_still_says_so(self):
        [item] = items(deployments=[deployment(status="failed", finished_at=T0)])
        self.assertEqual(item.message, "no reason recorded")

    def test_a_later_merges_deployment_supersedes_a_failed_one(self):
        failed = deployment(status="failed", finished_at=T0)
        later = deployment("b" * 40, started_at="2026-11-18T11:00:00Z", pr=7)
        self.assertEqual(items(deployments=[later, failed]), [])

    def test_the_latest_deployment_of_each_project(self):
        other = deployment(project="example/other", sha="c" * 40)
        later = deployment("b" * 40, started_at="2026-11-18T11:00:00Z")
        self.assertEqual([d["sha"] for d in latest_deployments([later, deployment(), other])], ["b" * 40, "c" * 40])

    def test_a_pending_or_deployed_deployment_needs_nothing(self):
        self.assertEqual(items(deployments=[deployment(), deployment("b" * 40, status="deployed")]), [])


class TestOrder(unittest.TestCase):

    def test_tick_failures_then_prs_then_deployments(self):
        found = items([project(last_error="boom", last_error_at=T0)], [pr(status="needs_human")],
                      [deployment(status="failed", finished_at=T0)])
        self.assertEqual([item.kind for item in found], [TICK_FAILED, NEEDS_HUMAN, DEPLOY_FAILED])

    def test_the_kinds(self):
        self.assertEqual(KINDS, (TICK_FAILED, MERGE_REFUSED, NEEDS_HUMAN, DEPLOY_FAILED))


class TestFindings(unittest.TestCase):

    def test_new_items_in_full_then_still_open_ones_in_a_line(self):
        failing = Item(project=SLUG, kind=TICK_FAILED, event_at=EPOCH, message="recipe-box: the tick failed: no token")
        refused = Item(project=SLUG, kind=MERGE_REFUSED, event_at=EPOCH - 5 * HOUR, pr=6, title="Show the list",
                       url=f"https://github.com/{SLUG}/pull/6")

        text = findings([failing], [refused], now=EPOCH + 2 * HOUR)

        self.assertEqual(text.splitlines(), [
            "New since your last check (1):",
            f"1. {SLUG} · tick_failed",
            "   its tick fails, since 2 h ago:",
            "   recipe-box: the tick failed: no token",
            "",
            "Still open from before (1):",
            f'- {SLUG}#6 · merge_refused · 7 h ago: "Show the list"',
        ])

    def test_each_kind_says_what_happened(self):
        now = EPOCH + HOUR
        refused = Item(project=SLUG, kind=MERGE_REFUSED, event_at=EPOCH, pr=6, title="Show the list",
                       url=f"https://github.com/{SLUG}/pull/6")
        handed = Item(project=SLUG, kind=NEEDS_HUMAN, event_at=EPOCH, pr=7, title="Search")
        failed = Item(project=SLUG, kind=DEPLOY_FAILED, event_at=EPOCH, pr=6, sha="a" * 40, message="build failed")

        self.assertEqual(refused.details(now), [
            "GitHub refused to merge \"Show the list\" 1 h ago, though it's approved and green",
            f"PR: https://github.com/{SLUG}/pull/6",
        ])
        self.assertEqual(handed.details(now), ['"Search" was handed to a person 1 h ago'])
        self.assertEqual(failed.details(now), ["the deployment of aaaaaaa failed 1 h ago:", "build failed"])
        self.assertEqual(failed.summary(now), f"{SLUG}#6 · deploy_failed · 1 h ago: build failed")

    def test_the_reason_names_the_first_items_and_counts_the_rest(self):
        new = [Item(project=f"example/p{n}", kind=TICK_FAILED, event_at=EPOCH) for n in range(5)]
        self.assertEqual(describe(new), "5 new: example/p0 tick_failed; example/p1 tick_failed; "
                                        "example/p2 tick_failed and 2 more")

    def test_an_item_is_new_after_the_last_successful_check(self):
        item = Item(project=SLUG, kind=TICK_FAILED, event_at=EPOCH)
        self.assertEqual((item.is_new(None), item.is_new(EPOCH - 1), item.is_new(EPOCH)), (True, True, False))


class TestAgo(unittest.TestCase):

    def test_minutes_then_hours_then_days(self):
        self.assertEqual([ago(s) for s in (0, 30, 40 * 60, 5 * HOUR, 47 * HOUR, 72 * HOUR)],
                         ["1 min", "1 min", "40 min", "5 h", "47 h", "3 d"])


if __name__ == "__main__":
    unittest.main()
