"""watch: what makes a PR mergeable, what gets merged, and what gets said.

What has to hold:
- approval is the approver's latest decisive review, of the head commit, and
  nothing else: not an approval from before the last push, not anyone else's,
  not a label or a /approve comment;
- a PR is merged only when it's approved and its `check` is green, never while
  it's a draft, and only at the commit that was approved and tested;
- each state is said once, not on every tick, and a merge GitHub refuses is
  said once while the PR stays open;
- a PR the owner merged becomes a pending deployment like one the graph
  merged, and a closed one gives its issue back (agent:working comes off).
"""
import unittest

from graphs.coding.nodes.watch import ci_state, origin_of, review_state, watch_node
from graphs.coding.utils.github import GitHubError
from tests.graphs.coding.fakes import APPROVER, BOT, SLUG, CodingCase, sha

HEAD = sha(1)


def _review(id, state="APPROVED", login=APPROVER, commit=HEAD):
    return {"id": id, "login": login, "state": state, "commit_id": commit}


def _run(id=1, name="check", status="completed", conclusion="success", app="github-actions"):
    return {"id": id, "name": name, "status": status, "conclusion": conclusion, "url": f"https://example.com/{id}",
            "app": app}


class TestApproval(unittest.TestCase):
    """review_state: only the approver's latest decisive review, of the head commit, approves."""

    def state(self, reviews, head=HEAD):
        return review_state(reviews, APPROVER, head)[0]

    def test_the_approvers_approval_of_the_head_commit_counts(self):
        self.assertEqual(self.state([_review(1)]), "approved")

    def test_an_approval_from_before_the_last_push_does_not_count(self):
        self.assertEqual(self.state([_review(1, commit=sha(1))], head=sha(2)), "none")

    def test_nobody_elses_approval_counts(self):
        self.assertEqual(self.state([_review(1, login=BOT), _review(2, login="someone")]), "none")

    def test_the_latest_decisive_review_wins(self):
        self.assertEqual(self.state([_review(1), _review(2, "CHANGES_REQUESTED")]), "changes_requested")
        self.assertEqual(self.state([_review(1, "CHANGES_REQUESTED"), _review(2)]), "approved")

    def test_an_approval_github_dismissed_does_not_count(self):
        self.assertEqual(self.state([_review(1), _review(2, "DISMISSED")]), "none")

    def test_a_review_that_only_comments_leaves_the_verdict_as_it_was(self):
        self.assertEqual(self.state([_review(1), _review(2, "COMMENTED")]), "approved")
        self.assertEqual(self.state([_review(1, "COMMENTED")]), "none")

    def test_the_order_is_the_reviews_not_the_lists(self):
        self.assertEqual(self.state([_review(2), _review(1, "CHANGES_REQUESTED")]), "approved")

    def test_logins_match_in_any_case(self):
        self.assertEqual(self.state([_review(1, login=APPROVER.upper())]), "approved")

    def test_changes_requested_of_an_older_commit_waits_for_a_new_review(self):
        self.assertEqual(self.state([_review(1, "CHANGES_REQUESTED", commit=sha(1))], head=sha(2)), "none")


class TestCiState(unittest.TestCase):
    """ci_state: the run named `check` from GitHub Actions, the one branch protection requires."""

    def test_no_check_run_is_missing_whatever_else_ran(self):
        self.assertEqual(ci_state([])[0], "missing")
        self.assertEqual(ci_state([_run(name="lint")])[0], "missing")

    def test_a_check_run_another_app_posted_does_not_count(self):
        """Any GitHub App with checks:write can post a green run named `check`."""
        self.assertEqual(ci_state([_run(app="some-app")]), ("missing", None))
        state, run = ci_state([_run(1, conclusion="failure"), _run(2, app="some-app")])
        self.assertEqual((state, run["id"]), ("red", 1))

    def test_a_run_still_going_is_pending(self):
        self.assertEqual(ci_state([_run(status="in_progress", conclusion="")])[0], "pending")

    def test_only_success_is_green(self):
        self.assertEqual(ci_state([_run()])[0], "green")
        for conclusion in ("failure", "cancelled", "timed_out", "skipped"):
            with self.subTest(conclusion=conclusion):
                self.assertEqual(ci_state([_run(conclusion=conclusion)])[0], "red")

    def test_the_newest_run_counts(self):
        state, run = ci_state([_run(1, conclusion="failure"), _run(2)])
        self.assertEqual((state, run["id"]), ("green", 2))


class TestOrigin(unittest.TestCase):
    def test_the_mac_skills_branches_come_from_the_mac(self):
        self.assertEqual(origin_of("agent/5-show-progress"), "mac")
        self.assertEqual(origin_of("fix-the-build"), "unknown")


class WatchCase(CodingCase):
    async def tick(self):
        return (await watch_node(self.state()))["report"]

    def ready(self, number=6, **pr):
        """An open PR whose `check` is green and that the approver approved."""
        self.github.add_pr(number, **pr)
        self.github.check(self.github.prs[number]["head_sha"])
        self.github.review(number)


class TestMerging(WatchCase):

    async def test_approved_and_green_is_squash_merged_at_its_head_and_deployed(self):
        self.ready()

        report = await self.tick()

        self.assertEqual(report, ['french-learning-cards: merged #6 "Show progress through the deck", deploying'])
        self.assertEqual(self.github.written("squash_merge"), [("squash_merge", 6, sha(6))])
        self.assertEqual(self.github.written("delete_branch"), [("delete_branch", "agent/6-show-progress")])
        row = self.row(6)
        self.assertEqual((row["status"], row["merged_sha"]), ("merged", self.github.merge_commit))
        deployments = self.store.deployments(SLUG)
        self.assertEqual([(d["sha"], d["pr"], d["status"]) for d in deployments],
                         [(self.github.merge_commit, 6, "pending")])

    async def test_approved_but_not_green_is_not_merged(self):
        for number, conclusion, status in ((6, "failure", "completed"), (7, "", "in_progress")):
            self.github.add_pr(number)
            self.github.check(sha(number), conclusion=conclusion, status=status)
            self.github.review(number)
        self.github.add_pr(8)
        self.github.review(8)

        await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])
        self.assertEqual([self.row(n)["ci_state"] for n in (6, 7, 8)], ["red", "pending", "missing"])

    async def test_approved_with_a_green_check_from_another_app_is_not_merged(self):
        self.github.add_pr(6)
        self.github.check(sha(6), app="some-app")
        self.github.review(6)

        await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])
        self.assertEqual(self.row(6)["ci_state"], "missing")

    async def test_green_but_not_approved_is_not_merged(self):
        self.github.add_pr(6)
        self.github.check(sha(6))

        report = await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])
        self.assertEqual(report, ['french-learning-cards: #6 "Show progress through the deck" is green and waiting '
                                  f'for your review: https://github.com/{SLUG}/pull/6'])

    async def test_an_approval_from_before_the_last_push_is_not_merged(self):
        self.ready()
        self.github.push(6, sha(60))
        self.github.check(sha(60))

        report = await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])
        self.assertIn("waiting for your review", report[0])

    async def test_anyone_elses_approval_is_not_merged(self):
        self.github.add_pr(6)
        self.github.check(sha(6))
        self.github.review(6, login="someone")

        await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])

    async def test_a_label_or_an_approve_comment_is_not_an_approval(self):
        self.github.add_pr(6)
        self.github.check(sha(6))
        self.github.labels_of[6] = ["approved"]
        self.github.review(6, state="COMMENTED")  # "/approve", as the approver's comment on the PR

        await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])
        self.assertEqual(self.row(6)["review_state"], "none")

    async def test_a_draft_is_never_merged_and_that_is_said_once(self):
        self.ready(draft=True)

        first, second = await self.tick(), await self.tick()

        self.assertEqual(self.github.written("squash_merge"), [])
        self.assertEqual(first, ['french-learning-cards: #6 "Show progress through the deck" is approved and green, '
                                 "but it's a draft, so it wasn't merged"])
        self.assertEqual(second, [])
        self.assertEqual(self.row(6)["status"], "open")

    async def test_a_merge_github_refuses_is_said_once_and_the_pr_stays_open(self):
        self.ready()
        self.github.fail["squash_merge"] = GitHubError("merging failed: Head branch was modified (HTTP 409)")

        first, second = await self.tick(), await self.tick()

        self.assertEqual(first, ['french-learning-cards: couldn\'t merge #6 "Show progress through the deck": '
                                 'merging failed: Head branch was modified (HTTP 409)'])
        self.assertEqual(second, [])
        self.assertEqual(self.row(6)["status"], "open")
        self.assertEqual(self.store.deployments(SLUG), [])

    async def test_a_branch_that_cannot_be_deleted_is_said_but_the_merge_stands(self):
        self.ready()
        self.github.fail["delete_branch"] = GitHubError("deleting branch agent/6-show-progress failed: HTTP 403")

        report = await self.tick()

        self.assertEqual(len(report), 2)
        self.assertIn("couldn't delete branch agent/6-show-progress", report[1])
        self.assertEqual(self.row(6)["status"], "merged")


class TestAProjectThatDoesNotDeploy(WatchCase):
    deploy_backend = "none"

    async def test_a_merge_asks_for_no_deployment(self):
        self.ready()

        report = await self.tick()

        self.assertEqual(report, ['french-learning-cards: merged #6 "Show progress through the deck"'])
        self.assertEqual(self.store.deployments(SLUG), [])


class TestSayingItOnce(WatchCase):

    async def test_green_and_waiting_is_said_once(self):
        self.github.add_pr(6)
        self.github.check(sha(6))

        first, second = await self.tick(), await self.tick()

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    async def test_a_new_commit_is_news_again(self):
        self.github.add_pr(6)
        self.github.check(sha(6))
        await self.tick()
        self.github.push(6, sha(60))
        self.github.check(sha(60))

        self.assertEqual(len(await self.tick()), 1)

    async def test_red_ci_is_said_once_per_commit(self):
        self.github.add_pr(6)
        run = self.github.check(sha(6), conclusion="failure")

        first, second = await self.tick(), await self.tick()
        self.github.push(6, sha(60))
        self.github.check(sha(60), conclusion="failure")
        third = await self.tick()

        self.assertEqual(first, [f'french-learning-cards: #6 "Show progress through the deck": its `check` failed: '
                                 f'{run["url"]}'])
        self.assertEqual(second, [])
        self.assertEqual(len(third), 1)

    async def test_changes_requested_is_said_once_per_review(self):
        self.github.add_pr(6)
        self.github.check(sha(6))
        self.github.review(6, state="CHANGES_REQUESTED")

        first, second = await self.tick(), await self.tick()

        self.assertEqual(first, ['french-learning-cards: #6 "Show progress through the deck": cheungyang requested '
                                 f'changes: https://github.com/{SLUG}/pull/6'])
        self.assertEqual(second, [])

    async def test_ci_still_running_says_nothing(self):
        self.github.add_pr(6)
        self.github.check(sha(6), status="in_progress")

        self.assertEqual(await self.tick(), [])

    async def test_a_missing_check_is_news_only_once_it_stays_missing(self):
        self.github.add_pr(6)

        first, second, third = await self.tick(), await self.tick(), await self.tick()

        self.assertEqual(first, [])
        self.assertEqual(second, [f'french-learning-cards: #6 "Show progress through the deck" has no `check` run '
                                  f'on {sha(6)[:7]}: https://github.com/{SLUG}/pull/6'])
        self.assertEqual(third, [])

    async def test_a_pr_that_cannot_be_read_is_skipped_said_once_and_the_others_go_on(self):
        self.github.add_pr(6)
        self.ready(7)
        reads = self.github.check_runs

        async def flaky(repo, commit):
            if commit == sha(6):
                raise GitHubError("reading the checks failed: HTTP 502")
            return await reads(repo, commit)

        self.github.check_runs = flaky

        first, second = await self.tick(), await self.tick()

        self.assertEqual(first[0], 'french-learning-cards: couldn\'t check #6 "Show progress through the deck": '
                                   'reading the checks failed: HTTP 502')
        self.assertIn("merged #7", first[1])
        self.assertEqual(second, [])


class TestRecording(WatchCase):

    async def test_a_new_pr_is_recorded_with_its_issue_and_where_it_came_from(self):
        self.github.add_pr(6, issues=(5,))
        self.github.add_pr(9, branch="fix-the-build", issues=())
        self.github.check(sha(6))

        await self.tick()

        six, nine = self.row(6), self.row(9)
        self.assertEqual((six["issue"], six["origin"], six["branch"], six["head_sha"]),
                         (5, "mac", "agent/6-show-progress", sha(6)))
        self.assertEqual((six["ci_state"], six["review_state"], six["status"]), ("green", "none", "open"))
        self.assertEqual((nine["issue"], nine["origin"]), (None, "unknown"))

    async def test_where_a_pr_came_from_is_never_rewritten(self):
        self.store.save_pr(SLUG, 6, origin="e2b", status="open", head_sha=sha(6))
        self.github.add_pr(6)

        await self.tick()

        self.assertEqual(self.row(6)["origin"], "e2b")

    async def test_prs_by_anyone_else_are_left_alone(self):
        self.github.add_pr(6, author="someone")
        self.github.check(sha(6))
        self.github.review(6)

        self.assertEqual(await self.tick(), [])
        self.assertIsNone(self.row(6))
        self.assertEqual(self.github.writes, [])

    async def test_a_reopened_pr_is_open_again(self):
        self.store.save_pr(SLUG, 6, status="closed", head_sha=sha(6))
        self.github.add_pr(6)

        await self.tick()

        self.assertEqual(self.row(6)["status"], "open")


class TestSettling(WatchCase):
    """PRs the graph tracks that GitHub no longer lists as open."""

    async def test_a_pr_the_owner_merged_becomes_a_pending_deployment(self):
        self.github.add_pr(6)
        await self.tick()
        self.github.merge_by(6, APPROVER, commit="e" * 40)

        report = await self.tick()

        self.assertEqual(report, ['french-learning-cards: #6 "Show progress through the deck" was merged by '
                                  'cheungyang, deploying'])
        row = self.row(6)
        self.assertEqual((row["status"], row["merged_sha"]), ("merged", "e" * 40))
        self.assertEqual([(d["sha"], d["pr"], d["status"]) for d in self.store.deployments(SLUG)],
                         [("e" * 40, 6, "pending")])
        self.assertEqual(self.github.written("squash_merge"), [])

    async def test_a_closed_pr_takes_agent_working_off_its_issue(self):
        self.github.add_pr(6, issues=(5,))
        await self.tick()
        self.github.labels_of[5] = ["agent:ready", "agent:working"]
        self.github.prs[6]["state"] = "CLOSED"

        first, second = await self.tick(), await self.tick()

        self.assertEqual(first, ['french-learning-cards: #6 "Show progress through the deck" was closed without '
                                 'merging; took agent:working off #5'])
        self.assertEqual(second, [])
        self.assertEqual(self.github.written("remove_label"), [("remove_label", 5, "agent:working")])
        self.assertEqual(self.row(6)["status"], "closed")

    async def test_a_closed_pr_whose_issue_isnt_claimed_takes_nothing_off(self):
        self.github.add_pr(6, issues=(5,))
        await self.tick()
        self.github.labels_of[5] = ["agent:ready"]
        self.github.prs[6]["state"] = "CLOSED"

        report = await self.tick()

        self.assertEqual(report, ['french-learning-cards: #6 "Show progress through the deck" was closed without '
                                  'merging'])
        self.assertEqual(self.github.written("remove_label"), [])

    async def test_a_closed_pr_github_cant_tell_about_is_tried_again(self):
        self.github.add_pr(6, issues=(5,))
        await self.tick()
        self.github.labels_of[5] = ["agent:working"]
        self.github.prs[6]["state"] = "CLOSED"
        self.github.fail["issue_labels"] = GitHubError("reading the labels failed: HTTP 502")

        first = await self.tick()
        self.assertIn("couldn't check #6", first[0])
        self.assertEqual(self.row(6)["status"], "open")

        del self.github.fail["issue_labels"]
        await self.tick()
        self.assertEqual(self.row(6)["status"], "closed")

    async def test_a_merged_pr_is_not_looked_at_again(self):
        self.ready()
        await self.tick()
        self.github.fail["pr"] = GitHubError("should not be asked")

        self.assertEqual(await self.tick(), [])


if __name__ == "__main__":
    unittest.main()
