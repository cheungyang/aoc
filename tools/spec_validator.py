import os
from typing import Optional
from langchain_core.tools import tool
from core.prompts.spec_validator import SpecValidatorPrompt
from core.tooling import format_tool_response


def resolve_path(path: str) -> str:
    """The spec's absolute path; a relative one is read from the working directory, the repo root."""
    abs_path = os.path.abspath(path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Path not found at '{abs_path}' (resolved from system root).")
    return abs_path


@tool
async def spec_validator(
    spec_path: str,
    project_path: Optional[str] = None,
    caller: Optional[str] = None
) -> str:
    """
    Evaluates whether a target Markdown specification is 100% self-contained,
    unambiguous, and ready for autonomous execution, before the work is queued as a GitHub issue.
    
    Checklist:
    1. Are explicit target file paths defined?
    2. Are exact data schemas/types specified?
    3. Are Acceptance Criteria written in testable Given-When-Then format?
    4. Is there an explicit verification command provided?

    Args:
        spec_path: Path to the Markdown specification file from system root.
        project_path: Root directory of the project (optional).
        caller: The ID of the triggering agent (e.g., 'software-planner').
    """
    if not spec_path:
        return format_tool_response("spec_validator", payload="", errors="Error: 'spec_path' is required.")

    # Resolve spec path strictly from system root
    try:
        target_path = resolve_path(spec_path)
    except Exception as e:
        return format_tool_response("spec_validator", payload="", errors=f"Error: {e}")

    try:
        with open(target_path, "r", encoding="utf-8") as f:
            spec_content = f.read()
    except Exception as e:
        return format_tool_response("spec_validator", payload="", errors=f"Error reading spec file: {e}")

    prompt = SpecValidatorPrompt(spec_text=spec_content).render()

    try:
        from tools.agent_call import agent_call
        tool_res = await agent_call.ainvoke({
            "agent_id": "graph-worker",
            "prompt": prompt,
            "channel": "software-planning"
        })
        payload_str = str(tool_res)
    except Exception as e:
        payload_str = f"""<spec_validation_result>
  <verdict>FAIL</verdict>
  <unambiguous>false</unambiguous>
  <missing_assumptions>
    <item>Spec validation tool execution failed: {e}</item>
  </missing_assumptions>
  <summary>Spec validation failed to complete due to error: {e}</summary>
</spec_validation_result>"""

    return format_tool_response("spec_validator", payload=payload_str, errors="None")
