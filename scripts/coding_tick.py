#!/usr/bin/env python3
"""Runs one tick of the coding graph (graphs/coding) for each enabled project.

Written for the `script-executor`'s five-minute schedule. For each project in
coding.db that is enabled, a tick advances the pending deployments and watches
the agent PRs: it merges what the approver approved once `check` is green, and
reports what changed. It prints those lines, and nothing at all when nothing
happened: the runner posts stdout to #software-dev as it is, and empty stdout
posts nothing.

One tick runs at a time: each holds the lock in coding.db, and a tick that
finds it held exits quietly. A project's failure is reported, once until it
changes, and the other projects still get their tick.

Ticking is off on a host with CODING_TICK_ENABLED=0, or while its pause file
exists (sessions/coding_tick.paused, or CODING_TICK_PAUSE_FILE), which
`coding_admin.py pause` and `resume` set and clear (graphs/coding/utils/host.py).
The tick then exits at once, saying nothing.

`--dry-run` reads GitHub and coding.db, and prints what a tick would post and
the GitHub writes it would make, writing neither: the graph runs on a copy of
coding.db, through a client that records writes instead of making them. It
works while ticking is off, and doesn't take the lock.

Exit codes:
    0  the tick ran, whether or not it had anything to say; or ticking is off,
       or another tick holds the lock
    1  the tick could not run (coding.db unreadable, --project not an enabled project)

Usage:
    scripts/coding_tick.py [--project OWNER/REPO] [--dry-run]
"""
import argparse
import asyncio
import contextlib
import os
import sys
import tempfile
from typing import Any, Dict, List, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bootstrap import ensure_project_interpreter, enter_project_root  # noqa: E402


def has_work(ctx) -> Tuple[bool, str]:
    """Scheduler gate: ticking is on here, and coding.db has an enabled project. Creates nothing."""
    from core.storage.coding_store import CodingStore
    from graphs.coding.utils.host import tick_enabled

    enabled, reason = tick_enabled()
    if not enabled:
        return False, reason
    store = CodingStore()
    if not store.exists() or not store.projects(enabled_only=True):
        return False, "no enabled project in coding.db"
    return True, "enabled projects to tick"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Run one coding tick.")
    parser.add_argument("--project", default="", help="Tick only this project (owner/repo).")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what a tick would post and do on GitHub; write nothing.")
    return parser.parse_args(argv)


def enabled_projects(store, slug: str = "") -> List[Dict[str, Any]]:
    """The projects this tick is for, without creating coding.db; LookupError if `slug` isn't one."""
    projects = store.projects(enabled_only=True) if store.exists() else []
    if slug:
        projects = [project for project in projects if project["slug"] == slug]
        if not projects:
            raise LookupError(f"{slug} isn't an enabled project in coding.db")
    return projects


def lock_owner() -> str:
    from graphs.coding.utils.host import host_name

    return f"{host_name()}:{os.getpid()}"


async def tick_all(store, projects: List[Dict[str, Any]], owner: str = "", dry_run: bool = False) -> List[str]:
    """Each project's lines, in turn. A project that fails is reported, once until its failure
    changes (projects.last_error), and the others still get their tick.

    With an `owner`, the tick lock is renewed before each project: a tick that lost it,
    being slower than its TTL, leaves the rest to the tick that took it over.
    """
    from graphs.coding.graph import create_graph, format_output, prepare_input
    from graphs.coding.utils import report

    graph = create_graph()
    sections = []
    for project in projects:
        if owner and not store.acquire_lock(owner):
            break
        try:
            state = await graph.ainvoke(prepare_input(project=project["slug"], db_path=store.path, dry_run=dry_run))
        except Exception as e:
            line = report.tick_failed(project, e)
            if store.record_error(project["slug"], line):
                sections.append(line)
            continue
        store.record_error(project["slug"], None)
        writes = [f"  would {write}" for write in state["github"].writes] if dry_run else []
        sections.append("\n".join(filter(None, [format_output(state), *writes])))
    return [section for section in sections if section]


def run(store, projects: List[Dict[str, Any]]) -> List[str]:
    """A real tick, holding the lock; nothing if another tick holds it."""
    owner = lock_owner()
    if not store.acquire_lock(owner):
        return []
    try:
        return asyncio.run(tick_all(store, projects, owner=owner))
    finally:
        store.release_lock(owner)


def dry_run(store, projects: List[Dict[str, Any]]) -> List[str]:
    """A tick on a copy of coding.db, through clients that record writes instead of making them."""
    with tempfile.TemporaryDirectory() as tmp:
        sections = asyncio.run(tick_all(store.copy_to(os.path.join(tmp, "coding.db")), projects, dry_run=True))
    return ["Dry run: nothing was written to GitHub or coding.db.", *sections] if sections else []


def main(argv=None) -> int:
    args = parse_args(argv)
    from core.storage.coding_store import CodingStore
    from graphs.coding.utils.host import tick_enabled

    if not args.dry_run and not tick_enabled()[0]:
        return 0
    store = CodingStore()
    try:
        projects = enabled_projects(store, args.project)
        if not projects:
            return 0
        # stdout is the post: anything else that prints goes to stderr, which the runner ignores on success.
        with contextlib.redirect_stdout(sys.stderr):
            sections = dry_run(store, projects) if args.dry_run else run(store, projects)
    except Exception as e:
        # A tick that can't run must be loud: it won't fix itself, and silence looks like an idle queue.
        print(f"🛑 The coding tick could not run: {e}", file=sys.stderr)
        return 1
    if sections:
        print("\n".join(sections))
    return 0


if __name__ == "__main__":
    ensure_project_interpreter()
    enter_project_root()
    sys.exit(main())
