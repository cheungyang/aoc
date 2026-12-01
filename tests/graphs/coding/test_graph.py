"""The compiled graph: its shape, and one tick through it end to end against GitHub in memory."""
import unittest
from unittest.mock import patch

from langgraph.checkpoint.memory import MemorySaver

from graphs.coding.utils.deploy import DeployStatus
from graphs.coding import graph as graph_module
from graphs.coding.graph import create_graph
from graphs.coding.nodes import deploy
from tests.graphs.coding.fakes import SLUG, CodingCase, FakeDeployer, sha

URL = "https://cheungyang.github.io/french-learning-cards/"


class TestTopology(unittest.TestCase):

    def test_three_nodes_without_a_checkpointer(self):
        graph = create_graph()
        self.assertIsNone(graph.checkpointer)
        self.assertEqual(set(graph.nodes) - {"__start__"}, {"scheduler", "deploy", "watch"})

    def test_a_checkpointer_it_is_handed_is_ignored(self):
        """Durable state is in coding.db and on GitHub, never in a checkpoint."""
        self.assertIsNone(create_graph(checkpointer=MemorySaver()).checkpointer)

    def test_the_loader_finds_the_adapters_on_the_graph_module(self):
        self.assertTrue(callable(graph_module.prepare_input))
        self.assertTrue(callable(graph_module.format_output))


class TestATick(CodingCase):

    async def tick(self):
        graph = create_graph()
        state = await graph.ainvoke(graph_module.prepare_input(project=SLUG, db_path=self.store.path,
                                                               github=self.github))
        return graph_module.format_output(state)

    async def test_deploy_runs_before_watch_so_a_new_merge_waits_for_the_next_tick(self):
        self.store.add_deployment(SLUG, "b" * 40, pr=5)
        self.github.add_pr(6)
        self.github.check(sha(6))
        self.github.review(6)
        deployer = FakeDeployer(DeployStatus("live", url=URL))

        with patch.object(deploy, "get_deployer", return_value=deployer):
            first = await self.tick()
            second = await self.tick()

        self.assertEqual(first.splitlines(), [
            f"french-learning-cards: deployed {URL} (#5)",
            'french-learning-cards: merged #6 "Show progress through the deck", deploying',
        ])
        self.assertEqual([target.sha for target in deployer.targets], ["b" * 40, self.github.merge_commit])
        self.assertEqual(second, f"french-learning-cards: deployed {URL} (#6)")

    async def test_a_tick_with_nothing_new_says_nothing(self):
        self.assertEqual(await self.tick(), "")
