"""The tick's state and the shapes the GitHub client returns."""
import operator
import os
import tempfile
import unittest
from typing import get_type_hints

from core.storage.coding_store import CodingStore
from graphs.coding.schemas import CheckRun, CodingState, Project, PullRequest, Review


class TestSchemas(unittest.TestCase):

    def test_the_report_is_added_up_across_nodes(self):
        """Each node returns only its own lines; LangGraph adds them to the others'."""
        report = get_type_hints(CodingState, include_extras=True)["report"]
        self.assertEqual(report.__metadata__, (operator.add,))

    def test_the_state_carries_what_the_nodes_share(self):
        self.assertEqual(set(get_type_hints(CodingState)),
                         {"slug", "db_path", "dry_run", "github", "project", "report"})

    def test_a_project_is_a_row_of_the_projects_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CodingStore(os.path.join(tmp, "coding.db"))
            store.add_project("o/r", "someone")
            self.assertEqual(set(get_type_hints(Project)), set(store.project("o/r")))

    def test_what_the_client_returns(self):
        self.assertEqual(set(get_type_hints(PullRequest)),
                         {"number", "title", "url", "state", "author", "branch", "head_sha", "body", "draft",
                          "issues", "merged_sha", "merged_by"})
        self.assertEqual(set(get_type_hints(Review)), {"id", "login", "state", "commit_id"})
        self.assertEqual(set(get_type_hints(CheckRun)), {"id", "name", "status", "conclusion", "url", "app"})


if __name__ == "__main__":
    unittest.main()
