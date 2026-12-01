"""deploy: each pending deployment is asked about once per tick, with the deployers in utils/deploy.

What has to hold: live is recorded, reported and posted on the PR; failed is
recorded with why; a deploy still on its way, or one GitHub can't tell about,
is said nothing of until the 30 minutes are up; and the deployer is asked
about the right commit, with the project's backend and the push identity.
"""
from unittest.mock import patch

from graphs.coding.utils.deploy import DeployStatus, get_deployer
from graphs.coding.nodes import deploy
from graphs.coding.nodes.deploy import deploy_config, deploy_node, timed_out
from graphs.coding.utils.github import GitHubError
from tests.graphs.coding.fakes import SLUG, CodingCase, FakeDeployer

MERGE = "c" * 40
URL = "https://cheungyang.github.io/french-learning-cards/"
LONG_AGO = "2026-01-01T00:00:00Z"


class DeployCase(CodingCase):
    def setUp(self):
        super().setUp()
        self.deployer = FakeDeployer()
        patcher = patch.object(deploy, "get_deployer", return_value=self.deployer)
        self.get_deployer = patcher.start()
        self.addCleanup(patcher.stop)

    async def tick(self):
        return (await deploy_node(self.state()))["report"]

    def deployment(self, sha=MERGE):
        return next(d for d in self.store.deployments(SLUG) if d["sha"] == sha)


class TestOutcomes(DeployCase):

    async def test_live_is_recorded_reported_and_posted_on_the_pr(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)
        self.deployer.status = DeployStatus("live", url=URL)

        report = await self.tick()

        self.assertEqual(report, [f"french-learning-cards: deployed {URL} (#6)"])
        stored = self.deployment()
        self.assertEqual((stored["status"], stored["url"]), ("deployed", URL))
        self.assertIsNotNone(stored["finished_at"])
        self.assertEqual(self.github.written("comment"), [("comment", 6, f"Deployed {MERGE[:7]}: {URL}")])

    async def test_a_failed_deploy_is_recorded_with_why(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)
        self.deployer.status = DeployStatus("failed", detail="build failed",
                                            log_url="https://github.com/o/r/actions/runs/9")

        report = await self.tick()

        self.assertEqual(report, [f"french-learning-cards: deploying #6 ({MERGE[:7]}) failed: build failed "
                                  "https://github.com/o/r/actions/runs/9"])
        stored = self.deployment()
        self.assertEqual(stored["status"], "failed")
        self.assertIn("build failed", stored["detail"])
        self.assertEqual(self.github.writes, [])

    async def test_a_deploy_on_its_way_says_nothing_and_stays_pending(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)

        self.assertEqual(await self.tick(), [])
        self.assertEqual((self.deployment()["status"], self.deployment()["detail"]), ("pending", "building"))

    async def test_github_not_answering_is_not_a_failed_deploy(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)
        self.deployer.status = DeployStatus("pending", infra_error="gh: HTTP 502")

        self.assertEqual(await self.tick(), [])
        self.assertEqual(self.deployment()["status"], "pending")

    async def test_not_live_within_30_minutes_is_a_failed_deploy(self):
        self.store.add_deployment(SLUG, MERGE, pr=6, now=LONG_AGO)
        self.deployer.status = DeployStatus("pending", detail="no `github-pages` deployment of ccccccc yet")

        report = await self.tick()

        self.assertIn("not live within 30 minutes (no `github-pages` deployment of ccccccc yet)", report[0])
        self.assertEqual(self.deployment()["status"], "failed")

    async def test_a_comment_that_fails_is_said_but_the_deploy_stands(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)
        self.deployer.status = DeployStatus("live", url=URL)
        self.github.fail["comment"] = GitHubError("commenting failed: HTTP 403")

        report = await self.tick()

        self.assertEqual(report[1], "french-learning-cards: couldn't post the live URL on #6: commenting failed: "
                                    "HTTP 403")
        self.assertEqual(self.deployment()["status"], "deployed")

    async def test_a_deployment_without_a_pr_is_named_by_its_commit(self):
        self.store.add_deployment(SLUG, MERGE)
        self.deployer.status = DeployStatus("live")

        self.assertEqual(await self.tick(), [f"french-learning-cards: deployed {MERGE[:7]}"])
        self.assertEqual(self.github.writes, [])

    async def test_settled_deployments_are_not_asked_about_again(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)
        self.deployer.status = DeployStatus("live", url=URL)
        await self.tick()

        self.assertEqual(await self.tick(), [])
        self.assertEqual(len(self.deployer.targets), 1)


class TestWhatTheDeployerIsAsked(DeployCase):

    async def test_the_merge_commit_with_the_projects_backend_and_the_push_identity(self):
        self.store.update_project(SLUG, deploy_environment="github-pages")
        self.store.add_deployment(SLUG, MERGE, pr=6)
        self.github.identity = "the push identity"

        await self.tick()

        target = self.deployer.targets[0]
        self.assertEqual((target.repo, target.sha, target.push_identity), (SLUG, MERGE, "the push identity"))
        self.assertEqual(target.config, {"backend": "github_pages", "environment": "github-pages"})
        self.get_deployer.assert_called_with(target.config)

    async def test_other_projects_deployments_are_left_alone(self):
        self.store.add_project("cheungyang/other", "cheungyang", deploy_backend="github_pages")
        self.store.add_deployment("cheungyang/other", MERGE, pr=1)

        await self.tick()

        self.assertEqual(self.deployer.targets, [])

    async def test_an_unknown_backend_fails_the_deployment(self):
        self.get_deployer.side_effect = get_deployer  # the real one, which refuses a backend it doesn't know
        self.store.update_project(SLUG, deploy_backend="netlfy")
        self.store.add_deployment(SLUG, MERGE, pr=6)

        report = await self.tick()

        self.assertIn("netlfy", report[0])
        self.assertEqual(self.deployment()["status"], "failed")


class TestAProjectThatDoesNotDeploy(DeployCase):
    deploy_backend = "none"

    async def test_its_deployer_is_never_asked(self):
        self.store.add_deployment(SLUG, MERGE, pr=6)

        self.assertEqual(await self.tick(), [])
        self.get_deployer.assert_not_called()


class TestHelpers(DeployCase):

    def test_the_deploy_config_is_what_v1s_deployers_read(self):
        self.assertEqual(deploy_config(self.project()), {"backend": "github_pages", "environment": ""})

    def test_thirty_minutes_after_the_merge_is_too_late(self):
        self.assertTrue(timed_out({"started_at": LONG_AGO}))
        self.store.add_deployment(SLUG, MERGE)
        self.assertFalse(timed_out(self.deployment()))
