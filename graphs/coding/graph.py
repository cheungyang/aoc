"""The coding graph: one tick for one project.

    START -> scheduler -> deploy -> watch -> END

`scheduler` loads the project and the GitHub client, `deploy` advances the
project's pending deployments, and `watch` goes through its agent PRs: it
merges what the approver approved once `check` is green, and reports what needs
a person. Each node returns the lines it has to report.
scripts/coding_tick.py runs one tick per enabled project while it holds the
tick lock in coding.db, and posts the lines.

What has to outlive a tick lives in coding.db and on GitHub, so the graph
compiles without a checkpointer.
"""
from langgraph.graph import END, START, StateGraph

from graphs.coding.nodes.deploy import deploy_node
from graphs.coding.nodes.scheduler import scheduler_node
from graphs.coding.nodes.watch import watch_node
from graphs.coding.schemas import CodingState

# graphs_loader looks the adapters up on this module.
from graphs.coding.adapters import format_output, prepare_input  # noqa: F401


def create_graph(checkpointer=None, **kwargs):
    """Compiles one tick. `checkpointer` is accepted, because the loader passes one to every
    graph, and ignored: a checkpoint would put durable state somewhere a tick can't see."""
    workflow = StateGraph(CodingState)
    workflow.add_node("scheduler", scheduler_node)
    workflow.add_node("deploy", deploy_node)
    workflow.add_node("watch", watch_node)
    workflow.add_edge(START, "scheduler")
    workflow.add_edge("scheduler", "deploy")
    workflow.add_edge("deploy", "watch")
    workflow.add_edge("watch", END)
    return workflow.compile(checkpointer=None)
