from typing import Optional, Dict, Any, List
from langchain_core.tools import tool
from core.loaders.graphs_loader import GraphsLoader
from core.runtime.foundation.jobs import JobManager
from core.runtime.foundation.context import try_context
from core.tooling import format_tool_response

def _coding_status() -> str:
    """The coding graph's status, read from coding.db rather than a checkpoint.

    The tick runs without a checkpointer on purpose: its durable state is
    coding.db and GitHub. So the checkpoint probe below finds nothing for it,
    and without this the tool would report "no active subgraphs" while PRs
    waited on CI, a review or a deploy.

    Each project is reported on its own, named, and only when something is in
    flight or wrong: its last error, its open PRs, a pending deployment, or a
    latest deployment that failed.
    """
    try:
        from core.storage.coding_store import CodingStore

        store = CodingStore()
        if not store.exists():
            return ""
        sections = [_project_status(store, project) for project in store.projects()]
        return "\n\n".join(section for section in sections if section)
    except Exception:
        # An unreadable coding.db must not take down the status of every other graph.
        return ""


def _project_status(store, project: Dict[str, Any]) -> str:
    """One project's lines; "" when nothing is in flight or wrong."""
    slug = project["slug"]
    lines = [f"  last error: {project['last_error']}"] if project["last_error"] else []
    for pr in store.prs(slug):
        if pr["status"] == "needs_human":
            lines.append(f"  #{pr['number']} \"{pr['title']}\": needs a person, {pr['url']}")
        elif pr["status"] == "open":
            lines.append(f"  #{pr['number']} \"{pr['title']}\": ci {pr['ci_state'] or '-'}, "
                         f"review {pr['review_state'] or '-'}, {pr['url']}")
    deployments = store.deployments(slug)  # oldest first
    for deployment in deployments:
        if deployment["status"] == "pending":
            lines.append(f"  deployment of {_deployed(deployment)}: pending since {deployment['started_at']}")
    if deployments and deployments[-1]["status"] == "failed":
        latest = deployments[-1]
        lines.append(f"  deployment of {_deployed(latest)} failed: {latest['detail'] or 'no reason recorded'}")
    if not lines:
        return ""
    state = "" if project["enabled"] else " (disabled)"
    return "\n".join([f"[{slug}]{state}", *lines])


def _deployed(deployment: Dict[str, Any]) -> str:
    """The commit a deployment is of, and the PR that merged it: "4f2a9c1 (#6)"."""
    pr = f" (#{deployment['pr']})" if deployment["pr"] else ""
    return f"{deployment['sha'][:7]}{pr}"


@tool
def graph_status(graph_name: Optional[str] = None, channel: Optional[str] = None) -> str:
    """
    Retrieves the status of active or paused/interrupted subgraphs in the current conversation.
    Use this to check if a multi-agent graph (e.g. 'content_creation', 'coding') is currently 
    running or awaiting user approval/feedback in this channel.

    Args:
        graph_name: (Optional) Specific graph name to query (e.g. 'content_creation', 'coding'). 
                    If omitted, checks all registered subgraphs.
        channel: (Optional) Specific channel name. If omitted, automatically uses the current 
                 channel from context.
    """
    try:
        loader = GraphsLoader()
        active_sess = try_context()
        channel_name = channel or (active_sess.channel_name if active_sess else "") or ""
        job_id = (active_sess.job_id if active_sess else None) or "default"
        
        if graph_name:
            graphs_to_check = [graph_name]
        else:
            graphs_to_check = [name for name in loader.list_graph_names() if loader.is_subgraph(name)]

        active_graphs = []
        inactive_graphs = []

        for name in graphs_to_check:
            graph_info = loader.get_graph(name)
            if not graph_info:
                continue

            graph = graph_info.get("graph")
            if graph is None and graph_info.get("create_graph") is not None:
                try:
                    graph = graph_info["create_graph"]()
                except Exception:
                    graph = None

            if not graph or not hasattr(graph, "get_state"):
                continue

            candidate_threads = []
            if active_sess:
                candidate_threads.append(active_sess.get_session_thread_id(name))
            if channel_name:
                clean_ch = channel_name.lstrip("#")
                for cand in [f"{name}:main:discord:{clean_ch}", f"{name}:{clean_ch}", f"graph:{name}:{clean_ch}"]:
                    if cand not in candidate_threads:
                        candidate_threads.append(cand)
            for default_cand in [f"{name}:default", f"graph:{name}:default"]:
                if default_cand not in candidate_threads:
                    candidate_threads.append(default_cand)

            state_found = None
            matched_thread = None

            for tid in candidate_threads:
                try:
                    cfg = {"configurable": {"thread_id": tid}}
                    snapshot = graph.get_state(cfg)
                    if snapshot and (getattr(snapshot, "next", None) or getattr(snapshot, "values", None)):
                        state_found = snapshot
                        matched_thread = tid
                        if getattr(snapshot, "next", None):
                            # Found an interrupted thread, break early
                            break
                except Exception:
                    continue

            if state_found:
                next_nodes = list(getattr(state_found, "next", []) or [])
                values = getattr(state_found, "values", {}) or {}
                
                info = {
                    "graph_name": name,
                    "thread_id": matched_thread,
                    "next_nodes": next_nodes,
                    "is_interrupted": len(next_nodes) > 0,
                    "values": values
                }
                
                if info["is_interrupted"]:
                    active_graphs.append(info)
                elif values:
                    inactive_graphs.append(info)

        # Check JobManager for any running background jobs
        running_jobs = []
        try:
            for job in JobManager().get_jobs():
                if job.status in ["running", "partial"]:
                    running_jobs.append(job)
        except Exception:
            pass

        coding = ""
        if not graph_name or graph_name == "coding":
            coding = _coding_status()

        if not active_graphs and not running_jobs and not coding:
            ch_str = f"#{channel_name}" if channel_name else "default channel"
            payload = (
                f"No active or paused subgraphs found in the current conversation context ({ch_str}).\n"
                "Messages sent by the user will be answered normally by this channel's agent."
            )
            return format_tool_response("graph_status", payload=payload, errors="None")

        lines = []
        if active_graphs:
            lines.append("=== Active Subgraph Status ===")
        for ag in active_graphs:
            gname = ag["graph_name"]
            nodes = ", ".join(ag["next_nodes"])
            lines.append(f"• Active Graph: {gname}")
            lines.append(f"  - Status: Paused / Awaiting Human Feedback (Interrupted)")
            lines.append(f"  - Waiting at Node(s): [{nodes}]")
            lines.append(f"  - Thread ID: {ag['thread_id']}")    
            lines.append(
                f"  - Routing Guidance: The user's next message in this conversation will be relayed "
                f"directly to the '{gname}' graph via graph_call to resume execution."
            )

        if coding:
            if lines:
                lines.append("")
            lines.append("=== Coding (coding.db) ===")
            lines.append(coding)
            # There is no interrupt to resume: the graph advances on its own
            # schedule, and an operator steers it through scripts/coding_admin.py.
            lines.append(
                "  - Routing Guidance: the coding graph advances on a 5-minute tick. "
                "It is not waiting on a reply here; use scripts/coding_admin.py to steer it."
            )

        if running_jobs:
            lines.append("\n=== Running Background Jobs ===")
            for j in running_jobs:
                lines.append(f"• Job ID: {j.job_id} | Agent: {j.agent_id} | Status: {j.status}")

        payload = "\n".join(lines)
        return format_tool_response("graph_status", payload=payload, errors="None")

    except Exception as e:
        return format_tool_response("graph_status", payload="", errors=f"Error checking graph status: {e}")
