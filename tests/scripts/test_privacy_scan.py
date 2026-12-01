"""The read-only privacy check on what a push would publish (scripts/privacy_scan.py).

Its result is the product: 0 must mean "checked and clean", never "couldn't check",
and a hit is reported by kind and place only, because the matched value is the
very thing that must not travel further.

Runs on throwaway repositories with a fake notes folder: never the real notes.
"""
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from core.git.privacy import NotesMissing
from scripts import privacy_scan


class TestScan(unittest.TestCase):

    NOTE = "the spare key hides under the third flower pot by the green door"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        top = Path(self.tmp.name)
        self.repo = top / "repo"
        self.repo.mkdir()
        self.pkm = top / "pkm"
        (self.pkm / "vault").mkdir(parents=True)
        (self.pkm / "vault" / "home.md").write_text(self.NOTE + "\n", encoding="utf-8")

        self.git("init", "-q")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        (self.repo / "keep.txt").write_text("unchanged\n", encoding="utf-8")
        (self.repo / "gone.txt").write_text("old\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()
        (self.repo / "new.md").write_text("hello\n", encoding="utf-8")
        (self.repo / "blob.bin").write_bytes(b"\0\1\2")
        (self.repo / "gone.txt").unlink()
        self.git("add", "-A")
        self.git("commit", "-qm", "Add new.md")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout

    def test_reads_changed_text_files_and_messages_only(self):
        texts = dict(privacy_scan.outgoing_texts(str(self.repo), self.base, "HEAD"))
        self.assertEqual(set(texts), {"new.md", "(commit messages)"})
        self.assertIn("Add new.md", texts["(commit messages)"])

    def test_leaves_the_clone_as_it_was(self):
        head, status = self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")
        privacy_scan.scan(str(self.repo), self.base, "HEAD", pkm=self.pkm)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (head, status))

    def test_clean_range_passes(self):
        self.assertEqual(privacy_scan.scan(str(self.repo), self.base, "HEAD", pkm=self.pkm), [])

    def test_line_from_the_notes_in_a_file_is_caught(self):
        (self.repo / "new.md").write_text(f"Context: {self.NOTE}.\n", encoding="utf-8")
        self.git("commit", "-qam", "Reword new.md")
        hits = privacy_scan.scan(str(self.repo), self.base, "HEAD", pkm=self.pkm)
        self.assertEqual([hit[0] for hit in hits], ["new.md"])

    def test_line_from_the_notes_in_the_pr_body_is_caught(self):
        hits = privacy_scan.scan(str(self.repo), self.base, "HEAD",
                                 {"PR body": f"Context: {self.NOTE}."}, pkm=self.pkm)
        self.assertEqual([hit[0] for hit in hits], ["PR body"])

    def test_refuses_without_notes(self):
        with self.assertRaises(NotesMissing):
            privacy_scan.scan(str(self.repo), self.base, "HEAD", pkm=Path(self.tmp.name) / "nothing")


class TestCommandLine(unittest.TestCase):

    def run_main(self, argv, result=None, error=None):
        out = io.StringIO()
        with mock.patch.object(privacy_scan, "scan", return_value=result or [], side_effect=error) as scan, \
                redirect_stdout(out):
            code = privacy_scan.main(argv)
        return code, out.getvalue(), scan

    def test_clean_exits_0(self):
        code, out, _ = self.run_main(["clone", "base", "head"])
        self.assertEqual(code, 0)
        self.assertIn("0 hit(s)", out)

    def test_hits_exit_1_and_say_where_without_the_value(self):
        code, out, _ = self.run_main(["clone", "base", "head"], result=[("PR body", 3, "email someone@example.com")])
        self.assertEqual(code, 1)
        self.assertIn("PR body:3: an email address", out)
        self.assertNotIn("someone@example.com", out)

    def test_no_notes_exits_2(self):
        code, out, _ = self.run_main(["clone", "base", "head"], error=NotesMissing("no notes"))
        self.assertEqual(code, 2)
        self.assertIn("can't check", out)

    def test_text_files_are_checked_under_their_names(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write("the body")
        self.addCleanup(Path(f.name).unlink)
        _, _, scan = self.run_main(["clone", "base", "head", "--text", f"PR body={f.name}"])
        scan.assert_called_once_with("clone", "base", "head", {"PR body": "the body"})

    def test_text_needs_a_name_and_a_file(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            privacy_scan.main(["clone", "base", "head", "--text", "no-equals-sign"])


if __name__ == "__main__":
    unittest.main()
