"""The spec validator's prompt: tools/spec_validator.py asks graph-worker whether
a spec is self-contained enough to be built with no one to ask."""
from dataclasses import dataclass

from core.prompts.base import Prompt


@dataclass
class SpecValidatorPrompt(Prompt):
    """Goldfish 0: judges the spec text alone, and fails anything that leans on
    context it wasn't given. The tool returns the model's
    <spec_validation_result> as it is."""

    template = "spec_validator/audit"

    spec_text: str
