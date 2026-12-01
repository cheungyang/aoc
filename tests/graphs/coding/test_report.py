"""The wording of the tick's lines: short, human, and starting with the project's name."""
import unittest

from graphs.coding.utils import report

PROJECT = {"name": "french-learning-cards"}
PR = {"number": 6, "title": "Show progress through the deck", "url": "https://github.com/o/r/pull/6",
      "head_sha": "abc1234def"}
DEPLOYMENT = {"sha": "c0ffee1234", "pr": 6}


class TestNaming(unittest.TestCase):

    def test_a_line_starts_with_the_projects_name(self):
        self.assertEqual(report.say(PROJECT, "hello"), "french-learning-cards: hello")

    def test_a_pr_is_its_number_and_title(self):
        self.assertEqual(report.named(PR), '#6 "Show progress through the deck"')
        self.assertEqual(report.named({"number": 6, "title": ""}), "#6")

    def test_details_are_one_short_line(self):
        self.assertEqual(report.brief("gh: failed\n  HTTP 502 "), "gh: failed HTTP 502")
        long = report.brief("x" * 500)
        self.assertEqual(len(long), report.DETAIL_CHARS)
        self.assertTrue(long.endswith("…"))


class TestPullRequestLines(unittest.TestCase):

    def test_merges(self):
        self.assertEqual(report.merged(PROJECT, PR, deploying=True),
                         'french-learning-cards: merged #6 "Show progress through the deck", deploying')
        self.assertEqual(report.merged(PROJECT, PR, deploying=False),
                         'french-learning-cards: merged #6 "Show progress through the deck"')
        self.assertEqual(report.merged_elsewhere(PROJECT, PR, "cheungyang", deploying=True),
                         'french-learning-cards: #6 "Show progress through the deck" was merged by cheungyang, '
                         'deploying')

    def test_closed(self):
        self.assertEqual(report.closed(PROJECT, PR, released=5),
                         'french-learning-cards: #6 "Show progress through the deck" was closed without merging; '
                         'took agent:working off #5')
        self.assertTrue(report.closed(PROJECT, PR, released=None).endswith("closed without merging"))

    def test_waiting_and_what_needs_a_person(self):
        self.assertEqual(report.waiting(PROJECT, PR),
                         'french-learning-cards: #6 "Show progress through the deck" is green and waiting for your '
                         'review: https://github.com/o/r/pull/6')
        self.assertEqual(report.red(PROJECT, PR, {"conclusion": "failure", "url": "https://example.com/run/1"}),
                         'french-learning-cards: #6 "Show progress through the deck": its `check` failed: '
                         'https://example.com/run/1')
        self.assertIn("its `check` ended cancelled", report.red(PROJECT, PR, {"conclusion": "cancelled"}))
        self.assertIn("cheungyang requested changes", report.changes_requested(PROJECT, PR, "cheungyang"))
        self.assertIn("has no `check` run on abc1234", report.missing(PROJECT, PR))
        self.assertIn("it's a draft, so it wasn't merged", report.draft_approved(PROJECT, PR))

    def test_what_went_wrong(self):
        self.assertEqual(report.merge_failed(PROJECT, PR, "HTTP 405"),
                         'french-learning-cards: couldn\'t merge #6 "Show progress through the deck": HTTP 405')
        self.assertIn("couldn't check #6", report.unchecked(PROJECT, PR, "HTTP 502"))
        self.assertIn("couldn't delete branch agent/6-x: HTTP 403",
                      report.branch_kept(PROJECT, "agent/6-x", "HTTP 403"))


class TestDeploymentLines(unittest.TestCase):

    def test_deployed(self):
        self.assertEqual(report.deployed(PROJECT, DEPLOYMENT, "https://example.com/site/"),
                         "french-learning-cards: deployed https://example.com/site/ (#6)")
        self.assertEqual(report.deployed(PROJECT, {"sha": "c0ffee1234", "pr": None}, ""),
                         "french-learning-cards: deployed c0ffee1")

    def test_failed(self):
        self.assertEqual(report.deploy_failed(PROJECT, DEPLOYMENT, "build failed", "https://example.com/run/9"),
                         "french-learning-cards: deploying #6 (c0ffee1) failed: build failed https://example.com/run/9")
        self.assertIn("couldn't post the live URL on #6", report.not_commented(PROJECT, 6, "HTTP 403"))

    def test_a_tick_that_failed(self):
        self.assertEqual(report.tick_failed(PROJECT, "no token"), "french-learning-cards: the tick failed: no token")


if __name__ == "__main__":
    unittest.main()
