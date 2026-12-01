"""coding_attention: Elephant is woken when the coding graph needs a person.

Reads coding.db (core/storage/coding_store.py), where the coding graph's ticks
record what they find, and asks `agents.software_planner.lib.coding_queue`
what needs Elephant: a project whose tick fails, a PR GitHub refused to merge
or one handed to a person, a deployment that failed. It fires only for items
whose event is newer than his last successful check (`ctx.last_success_at`),
so a handled item never wakes him twice, and a turn that failed leaves its
items new for the next run.

It runs only on the host that ticks (`tick_enabled`, the gate
coding_tick.has_work uses): coding.db is that host's own.

Findings: each new item in full, then the still-open ones in a line each. A
coding.db that can't be read fails the check, which the scheduler posts.
"""
from core.scheduler.preconditions.scan import Scan
from core.scheduler.spec import ScheduleContext, WorkDecision
from core.tooling import Report


class CodingAttention(Scan):
    """Something in coding.db needs Elephant (module docstring)."""
    type_name = "coding_attention"

    def scan(self, ctx: ScheduleContext, report: Report) -> WorkDecision:
        from core.storage.coding_store import CodingStore
        from graphs.coding.utils.host import tick_enabled
        from agents.software_planner.lib.coding_queue import attention_items, describe, findings

        enabled, why = tick_enabled()
        if not enabled:
            return WorkDecision(False, f"this host doesn't tick the coding projects: {why}")
        store = CodingStore()
        if not store.exists():
            return WorkDecision(False, "no coding.db on this host")

        items = attention_items(store.projects(), store.prs(), store.deployments())
        if not items:
            return WorkDecision(False, "nothing in coding.db needs a person")
        new = [item for item in items if item.is_new(ctx.last_success_at)]
        if not new:
            return WorkDecision(False, f"nothing new in coding.db ({len(items)} still open)")
        still_open = [item for item in items if not item.is_new(ctx.last_success_at)]
        return WorkDecision(True, describe(new), detail=findings(new, still_open, ctx.now))
