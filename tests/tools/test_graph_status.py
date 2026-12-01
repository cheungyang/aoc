import tempfile
import unittest
from unittest.mock import patch, MagicMock
import os
import sys

# Inject root
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from core.storage.coding_store import CodingStore
from tools.graph_status import _coding_status, graph_status
from core.tooling import format_tool_response
from core.runtime.foundation.context import current_execution_context
from core.runtime.foundation.jobs import Job
from core.runtime.foundation.context import ExecutionContext

class TestGraphStatusTool(unittest.IsolatedAsyncioTestCase):

    @patch('tools.graph_status._coding_status', return_value="")
    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_graph_status_no_active_graphs(self, mock_job_manager_class, mock_graphs_loader_class,
                                           _mock_coding):
        # The coding section reads coding.db; without this patch the test would
        # assert "nothing is active" against whatever the graph is working on.
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader
        mock_loader.list_graph_names.return_value = ["content_creation", "coding"]
        
        mock_graph = MagicMock()
        mock_graph.get_state.return_value = None
        mock_loader.get_graph.return_value = {"graph": mock_graph}

        mock_jm = MagicMock()
        mock_job_manager_class.return_value = mock_jm
        mock_jm.get_jobs.return_value = []

        result = graph_status.func(channel="general")
        self.assertIn("No active or paused subgraphs found", result)
        self.assertIn("#general", result)

    @patch('tools.graph_status._coding_status', return_value="")
    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_an_agents_own_graph_is_never_checked(self, mock_job_manager_class, mock_graphs_loader_class,
                                                  _mock_coding):
        """graphs/main and graphs/voice are agents' own graphs: built with no arguments, they'd fail."""
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader
        mock_loader.list_graph_names.return_value = ["main", "content_creation", "voice"]
        mock_loader.is_subgraph.side_effect = lambda name: name == "content_creation"
        mock_graph = MagicMock()
        mock_graph.get_state.return_value = None
        mock_loader.get_graph.return_value = {"graph": mock_graph}
        mock_job_manager_class.return_value.get_jobs.return_value = []

        graph_status.func(channel="general")
        mock_loader.get_graph.assert_called_once_with("content_creation")

    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_graph_status_with_interrupted_subgraph(self, mock_job_manager_class, mock_graphs_loader_class):
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader
        mock_loader.list_graph_names.return_value = ["content_creation"]

        mock_snapshot = MagicMock()
        mock_snapshot.next = ("hitl_image_and_plot_approval",)
        mock_snapshot.values = {
            "topic": "fish",
            "project_path": "pkm/wiki/software/first-words",
            "image_path": "images/fish.png",
            "video_plot_path": "plots/fish.md"
        }

        mock_graph = MagicMock()
        mock_graph.get_state.return_value = mock_snapshot
        mock_loader.get_graph.return_value = {"graph": mock_graph}

        mock_jm = MagicMock()
        mock_job_manager_class.return_value = mock_jm
        mock_jm.get_jobs.return_value = []

        result = graph_status.func(channel="content-creation")
        self.assertIn("Active Graph: content_creation", result)
        self.assertIn("hitl_image_and_plot_approval", result)
        self.assertIn("relay", result.lower())

    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    async def test_graph_status_ainvoke(self, mock_job_manager_class, mock_graphs_loader_class):
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader
        mock_loader.list_graph_names.return_value = ["content_creation"]

        mock_snapshot = MagicMock()
        mock_snapshot.next = ("hitl_image_and_plot_approval",)
        mock_snapshot.values = {
            "topic": "fish",
            "project_path": "pkm/wiki/software/first-words",
            "image_path": "images/fish.png",
            "video_plot_path": "plots/fish.md"
        }

        mock_graph = MagicMock()
        mock_graph.get_state.return_value = mock_snapshot
        mock_loader.get_graph.return_value = {"graph": mock_graph}

        mock_jm = MagicMock()
        mock_job_manager_class.return_value = mock_jm
        mock_jm.get_jobs.return_value = []

        result = await graph_status.ainvoke({"channel": "content-creation"})
        self.assertIn("Active Graph: content_creation", result)
        self.assertIn("hitl_image_and_plot_approval", result)

    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_graph_status_with_specific_graph_name(self, mock_job_manager_class, mock_graphs_loader_class):
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader

        mock_snapshot = MagicMock()
        mock_snapshot.next = ("plan_node",)
        mock_snapshot.values = {"query": "fix bug in parser"}

        mock_graph = MagicMock()
        mock_graph.get_state.return_value = mock_snapshot
        mock_loader.get_graph.return_value = {"graph": mock_graph}

        mock_jm = MagicMock()
        mock_job_manager_class.return_value = mock_jm
        mock_jm.get_jobs.return_value = []

        result = graph_status.func(graph_name="coding", channel="software-dev")
        self.assertIn("Active Graph: coding", result)
        self.assertIn("plan_node", result)

    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_graph_status_with_contextvar_channel(self, mock_job_manager_class, mock_graphs_loader_class):
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader
        mock_loader.list_graph_names.return_value = ["content_creation"]

        mock_snapshot = MagicMock()
        mock_snapshot.next = ("hitl_final_package_approval",)
        mock_snapshot.values = {"topic": "cat", "gate2_decision": "pending"}

        mock_graph = MagicMock()
        mock_graph.get_state.return_value = mock_snapshot
        mock_loader.get_graph.return_value = {"graph": mock_graph}

        mock_jm = MagicMock()
        mock_job_manager_class.return_value = mock_jm
        from core.runtime.foundation.sessions import SessionManager
        sess = SessionManager.get_session(agent_id="test", source="discord", channel="content-creation")
        token = current_execution_context.set(sess)
        try:
            result = graph_status.func()
            self.assertIn("Active Graph: content_creation", result)
            self.assertIn("hitl_final_package_approval", result)
        finally:
            current_execution_context.reset(token)

    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_graph_status_with_running_background_jobs(self, mock_job_manager_class, mock_graphs_loader_class):
        mock_loader = MagicMock()
        mock_graphs_loader_class.return_value = mock_loader
        mock_loader.list_graph_names.return_value = []

        mock_jm = MagicMock()
        mock_job_manager_class.return_value = mock_jm
        job = Job(
            job_id="job_456",
            agent_id="content-creator",
            session_id="main:discord:content-creation",
            started=100.0,
            updated=105.0,
            status="running",
            prompt="Generate video"
        )
        mock_jm.get_jobs.return_value = [job]

        result = graph_status.func(channel="content-creation")
        self.assertIn("Running Background Jobs", result)
        self.assertIn("job_456", result)
        self.assertIn("content-creator", result)

class TestCodingSection(unittest.TestCase):
    """The coding graph has no checkpoint to probe: its section is read from coding.db."""

    SLUG = "example/recipe-box"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        environ = patch.dict(os.environ, {"CODING_DB_PATH": os.path.join(tmp.name, "coding.db")})
        environ.start()
        self.addCleanup(environ.stop)
        self.store = CodingStore()

    def test_no_coding_db_or_nothing_in_flight_says_nothing(self):
        self.assertEqual(_coding_status(), "")
        self.store.add_project(self.SLUG, "someone")
        self.store.save_pr(self.SLUG, 5, status="merged")
        self.store.add_deployment(self.SLUG, "a" * 40, pr=5)
        self.store.finish_deployment(self.SLUG, "a" * 40, "deployed")
        self.assertEqual(_coding_status(), "")

    def test_open_prs_pending_deployments_and_the_last_error(self):
        self.store.add_project(self.SLUG, "someone")
        self.store.record_error(self.SLUG, "recipe-box: the tick failed: no token")
        self.store.save_pr(self.SLUG, 6, title="Show the list", ci_state="green", review_state="none",
                           url=f"https://github.com/{self.SLUG}/pull/6")
        self.store.save_pr(self.SLUG, 7, title="Search", status="needs_human",
                           url=f"https://github.com/{self.SLUG}/pull/7")
        self.store.add_deployment(self.SLUG, "b" * 40, pr=5, now="2026-11-18T10:00:00Z")

        self.assertEqual(_coding_status().splitlines(), [
            f"[{self.SLUG}]",
            "  last error: recipe-box: the tick failed: no token",
            f'  #6 "Show the list": ci green, review none, https://github.com/{self.SLUG}/pull/6',
            f'  #7 "Search": needs a person, https://github.com/{self.SLUG}/pull/7',
            "  deployment of bbbbbbb (#5): pending since 2026-11-18T10:00:00Z",
        ])

    def test_a_failed_deployment_counts_until_a_later_one_supersedes_it(self):
        self.store.add_project(self.SLUG, "someone", enabled=0)
        self.store.add_deployment(self.SLUG, "a" * 40, pr=5, now="2026-11-18T10:00:00Z")
        self.store.finish_deployment(self.SLUG, "a" * 40, "failed", detail="the Pages build failed")
        self.assertEqual(_coding_status().splitlines(), [
            f"[{self.SLUG}] (disabled)", "  deployment of aaaaaaa (#5) failed: the Pages build failed"])

        self.store.add_deployment(self.SLUG, "c" * 40, pr=6, now="2026-11-18T11:00:00Z")
        self.store.finish_deployment(self.SLUG, "c" * 40, "deployed")
        self.assertEqual(_coding_status(), "")

    def test_an_unreadable_coding_db_leaves_the_other_graphs_reported(self):
        with open(self.store.path, "w", encoding="utf-8") as f:
            f.write("not a database")
        self.assertEqual(_coding_status(), "")

    @patch('tools.graph_status.GraphsLoader')
    @patch('tools.graph_status.JobManager')
    def test_the_tool_shows_it_with_how_to_steer_it(self, mock_job_manager_class, mock_graphs_loader_class):
        mock_graphs_loader_class.return_value.list_graph_names.return_value = []
        mock_job_manager_class.return_value.get_jobs.return_value = []
        self.store.add_project(self.SLUG, "someone")
        self.store.save_pr(self.SLUG, 6, title="Show the list", ci_state="pending")

        result = graph_status.func(graph_name="coding", channel="software-dev")

        self.assertIn("=== Coding (coding.db) ===", result)
        self.assertIn('#6 "Show the list": ci pending', result)
        self.assertIn("scripts/coding_admin.py", result)


if __name__ == "__main__":
    unittest.main()
