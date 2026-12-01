"""A tick's input and its report, as the tick script and graphs_loader use them."""
import unittest

from graphs.coding.adapters import format_output, prepare_input


class TestAdapters(unittest.TestCase):

    def test_the_input_of_one_tick(self):
        github = object()
        state = prepare_input(project="o/r", db_path="/tmp/coding.db", github=github, dry_run=True)

        self.assertEqual(state, {"slug": "o/r", "db_path": "/tmp/coding.db", "github": github, "dry_run": True,
                                 "report": []})

    def test_the_project_can_be_the_query_as_graphs_loader_passes_it(self):
        state = prepare_input(" o/r ", caller="someone")

        self.assertEqual((state["slug"], state["db_path"], state["github"], state["dry_run"]), ("o/r", "", None, False))

    def test_the_report_is_its_lines(self):
        self.assertEqual(format_output({"report": ["a: one", "", "  ", "a: two"]}), "a: one\na: two")

    def test_nothing_to_say_is_an_empty_report(self):
        """The runner posts empty stdout as nothing at all."""
        self.assertEqual(format_output({"report": []}), "")
        self.assertEqual(format_output({}), "")


if __name__ == "__main__":
    unittest.main()
