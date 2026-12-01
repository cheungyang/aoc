"""The spec validator is the gate that stops work before it is queued on an
unbuildable spec.

Goldfish 0 has no memory by design: it must judge the spec text alone, so the
prompt has to carry the entire spec verbatim and state the zero-context rule
that makes an implicit requirement a failure rather than a detail to infer.
The other half of the contract is the <spec_validation_result> shape:
tools.spec_validator hands the raw model output on as it is, and writes the
same shape itself when the worker fails.
"""
import re
import unittest

from core.prompts.spec_validator import SpecValidatorPrompt


def _validator(spec_text):
    return SpecValidatorPrompt(spec_text=spec_text).render()


class SpecValidatorPromptInputTestCase(unittest.TestCase):
    def test_spec_text_reaches_the_prompt(self):
        """tools.spec_validator reads the file and passes its whole contents as
        the single positional argument."""
        prompt = _validator("SPEC_MARKER: build a widget")
        self.assertIn("SPEC_MARKER: build a widget", prompt)

    def test_spec_text_is_wrapped_in_the_spec_content_block(self):
        prompt = _validator("SPEC_MARKER")
        block = re.search(r"<spec_content>(.*?)</spec_content>", prompt, re.DOTALL)
        self.assertIsNotNone(block)
        self.assertIn("SPEC_MARKER", block.group(1))

    def test_multiline_spec_is_embedded_verbatim(self):
        """Specs are Markdown documents. Collapsing or truncating them would
        hide exactly the schema and path sections the checklist asks about."""
        spec = (
            "# Feature\n\n"
            "## Target files\n- core/widget.py\n\n"
            "## Acceptance Criteria\nGiven X, When Y, Then Z\n"
        )
        prompt = _validator(spec)
        self.assertIn(spec, prompt)

    def test_empty_spec_still_produces_a_well_formed_prompt(self):
        """An unreadable or empty spec must still reach the model as a spec to
        fail, not crash the tool before it can report anything."""
        prompt = _validator("")
        self.assertIn("<spec_content>", prompt)
        self.assertIn("</spec_content>", prompt)
        self.assertIn("<spec_validation_result>", prompt)


class SpecValidatorPromptRulesTestCase(unittest.TestCase):
    def test_zero_context_failure_stance_is_stated(self):
        """Without this line the model fills gaps with plausible assumptions,
        which is precisely the failure the gate exists to catch."""
        prompt = _validator("spec")
        self.assertIn("NO prior conversational memory", prompt)
        self.assertIn("MUST FAIL", prompt)

    def test_all_four_checklist_items_are_present(self):
        prompt = _validator("spec")
        self.assertIn("target file paths", prompt)
        self.assertIn("schemas/types", prompt)
        self.assertIn("Given-When-Then", prompt)
        self.assertIn("verification command", prompt)


class SpecValidatorPromptOutputContractTestCase(unittest.TestCase):
    def test_prompt_asks_for_the_spec_validation_result_block(self):
        prompt = _validator("spec")
        self.assertIn("<output_format>", prompt)
        self.assertIn("<spec_validation_result>", prompt)
        self.assertIn("</spec_validation_result>", prompt)

    def test_both_verdicts_are_offered(self):
        prompt = _validator("spec")
        self.assertIn("PASS", prompt)
        self.assertIn("FAIL", prompt)

    def test_the_result_example_offers_every_field_the_failure_branch_writes(self):
        """tools.spec_validator hand-writes this shape when the worker fails, so a
        renamed field here would leave its two branches speaking different dialects."""
        prompt = _validator("spec")
        example = re.search(r"<spec_validation_result>.*?</spec_validation_result>", prompt, re.DOTALL)
        self.assertIsNotNone(example, "prompt no longer contains a result example")
        for tag in ("verdict", "unambiguous", "missing_assumptions", "item", "summary"):
            with self.subTest(tag=tag):
                self.assertRegex(example.group(0), rf"(?s)<{tag}>.*?</{tag}>")

    def test_the_verdict_placeholder_is_neither_verdict(self):
        """A model that echoes the placeholder it was shown must not read as a PASS."""
        verdict = re.search(r"<verdict>(.*?)</verdict>", _validator("spec")).group(1)
        self.assertNotIn(verdict, ("PASS", "FAIL"))


if __name__ == "__main__":
    unittest.main()
