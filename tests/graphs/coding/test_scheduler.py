"""scheduler: the project's row and the GitHub client a tick acts through."""
from unittest.mock import patch

from graphs.coding.nodes import scheduler
from graphs.coding.nodes.scheduler import scheduler_node
from graphs.coding.utils.github import DryRunGitHub
from tests.graphs.coding.fakes import SLUG, CodingCase


class TestScheduler(CodingCase):

    async def test_it_loads_the_project_and_keeps_the_client_it_was_given(self):
        result = await scheduler_node(self.state(project=None))

        self.assertEqual(result["project"], self.project())
        self.assertIs(result["github"], self.github)

    async def test_without_a_client_it_makes_one_for_the_projects_push_identity(self):
        with patch.object(scheduler, "client_for", return_value="a client") as client_for:
            result = await scheduler_node(self.state(github=None))

        self.assertEqual(result["github"], "a client")
        self.assertEqual(client_for.call_args.args[0]["push_identity"], "aoc-bot")

    async def test_a_dry_run_wraps_the_client_so_it_writes_nothing(self):
        result = await scheduler_node(self.state(dry_run=True))

        self.assertIsInstance(result["github"], DryRunGitHub)
        self.assertIs(result["github"].inner, self.github)

    async def test_a_project_not_in_coding_db_stops_the_tick(self):
        with self.assertRaises(LookupError) as raised:
            await scheduler_node(self.state(slug="cheungyang/nothing"))

        self.assertIn("cheungyang/nothing", str(raised.exception))

    async def test_the_default_coding_db_is_the_configured_one(self):
        # conftest points CODING_DB_PATH at the test's own sessions directory.
        from core.storage.coding_store import CodingStore

        CodingStore().add_project(SLUG, "cheungyang")
        result = await scheduler_node({"slug": SLUG, "db_path": "", "github": self.github})

        self.assertEqual(result["project"]["slug"], SLUG)
