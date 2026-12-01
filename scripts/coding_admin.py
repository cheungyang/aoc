#!/usr/bin/env python3
"""Manages the coding graph (graphs/coding): its projects, and what its ticks recorded in coding.db.

    scripts/coding_admin.py project add OWNER/REPO --approver LOGIN [--auto-runs]
                            [--deploy BACKEND] [--environment ENV] [--check CMD]
    scripts/coding_admin.py project list
    scripts/coding_admin.py project set OWNER/REPO KEY=VALUE...
    scripts/coding_admin.py project enable|disable OWNER/REPO
    scripts/coding_admin.py prs [--project OWNER/REPO]
    scripts/coding_admin.py deployments [--project OWNER/REPO]
    scripts/coding_admin.py pause
    scripts/coding_admin.py resume
    scripts/coding_admin.py status

None of these touch GitHub or run a tick: they write coding.db or the pause
file, and the next tick acts on what they wrote. `project set` takes the
projects table's settings: name, enabled, auto_runs, approver, push_identity,
check_command, deploy_backend (github_pages, github_deployment or none),
deploy_environment and max_concurrent_runs. `pause` stops this host's ticks
until `resume`; a tick already running finishes.

Exit codes: 0 done, 1 failed, 2 operator error.
"""
import argparse
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bootstrap import ensure_project_interpreter, enter_project_root  # noqa: E402

ensure_project_interpreter()
enter_project_root()

from core.storage.coding_store import CodingStore, utc_now  # noqa: E402
from graphs.coding.utils import host  # noqa: E402
from graphs.coding.utils.deploy import BACKENDS  # noqa: E402

NO_DEPLOY = "none"


class AdminError(Exception):
    """An operator mistake, said without a traceback."""


# -- values --------------------------------------------------------------------

def repo_slug(value: str) -> str:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", value.strip()):
        raise AdminError(f"expected OWNER/REPO, got {value!r}")
    return value.strip()


def text(value: str) -> str:
    if not value.strip():
        raise AdminError("a value can't be empty")
    return value.strip()


def flag(value: str) -> int:
    lowered = value.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return 1
    if lowered in ("0", "false", "no", "off"):
        return 0
    raise AdminError(f"expected on or off, got {value!r}")


def backend(value: str) -> str:
    name = value.strip().lower()
    if name != NO_DEPLOY and name not in BACKENDS:
        raise AdminError(f"unknown deploy backend {value!r}: use {', '.join(sorted(BACKENDS))} or {NO_DEPLOY}")
    return name


def count(value: str) -> int:
    if not value.strip().isdigit() or int(value) < 1:
        raise AdminError(f"expected a whole number of at least 1, got {value!r}")
    return int(value)


# What `project set` may change, and how each value is read.
SETTINGS = {
    "name": text, "enabled": flag, "auto_runs": flag, "approver": text, "push_identity": text,
    "check_command": text, "deploy_backend": backend, "deploy_environment": str.strip, "max_concurrent_runs": count,
}


# -- output --------------------------------------------------------------------

def describe(project) -> str:
    """A project's settings, in one line."""
    environment = project["deploy_environment"]
    deploy = project["deploy_backend"] + (f" to {environment}" if environment else "")
    return (f"{project['name']}, {'enabled' if project['enabled'] else 'disabled'}, "
            f"approver {project['approver']}, acts as {project['push_identity']}, deploy {deploy}, "
            f"automatic runs {'on' if project['auto_runs'] else 'off'}, "
            f"runs at once {project['max_concurrent_runs']}, check `{project['check_command']}`")


def pr_line(pr) -> str:
    issue = f"#{pr['issue']}" if pr["issue"] else "-"
    return (f"{pr['project']}#{pr['number']}  {pr['status']}  ci {pr['ci_state'] or '-'}  "
            f"review {pr['review_state'] or '-'}  issue {issue}  {pr['origin']}  \"{pr['title']}\"  "
            f"(updated {pr['updated_at']})")


def deployment_line(deployment) -> str:
    pr = f"#{deployment['pr']}" if deployment["pr"] else "-"
    finished = f", finished {deployment['finished_at']}" if deployment["finished_at"] else ""
    extra = "  ".join(filter(None, (deployment["url"], deployment["detail"])))
    return (f"{deployment['project']}  {deployment['sha'][:7]}  {deployment['status']}  PR {pr}  "
            f"(merged {deployment['started_at']}{finished})" + (f"  {extra}" if extra else ""))


# -- commands ------------------------------------------------------------------

def project_add(store: CodingStore, args) -> None:
    slug = repo_slug(args.slug)
    settings = {"auto_runs": int(args.auto_runs), "deploy_backend": backend(args.deploy),
                "deploy_environment": args.environment.strip()}
    if settings["deploy_backend"] == "github_deployment" and not settings["deploy_environment"]:
        raise AdminError("--deploy github_deployment needs --environment: the GitHub environment its deploy job "
                         "reports to, e.g. production")
    if args.check is not None:
        settings["check_command"] = text(args.check)
    try:
        store.add_project(slug, text(args.approver), **settings)
    except sqlite3.IntegrityError:
        raise AdminError(f"{slug} is a project already: change it with `project set`")
    print(f"added {slug}: {describe(store.project(slug))}")


def project_list(store: CodingStore, args) -> None:
    projects = store.projects()
    for project in projects:
        print(f"{project['slug']}: {describe(project)}")
    if not projects:
        print("no projects yet: add one with `project add`")


def project_set(store: CodingStore, args) -> None:
    settings = {}
    for pair in args.settings:
        key, sep, value = pair.partition("=")
        if not sep or key not in SETTINGS:
            raise AdminError(f"expected KEY=VALUE with KEY one of {', '.join(SETTINGS)}, got {pair!r}")
        settings[key] = SETTINGS[key](value)
    change(store, args.slug, **settings)


def change(store: CodingStore, slug: str, **settings) -> None:
    slug = repo_slug(slug)
    if not store.update_project(slug, **settings):
        raise AdminError(f"there is no project {slug}: `project list` shows them")
    print(f"updated {slug}: {describe(store.project(slug))}")


def project_enable(store: CodingStore, args) -> None:
    change(store, args.slug, enabled=1)


def project_disable(store: CodingStore, args) -> None:
    change(store, args.slug, enabled=0)


def prs(store: CodingStore, args) -> None:
    rows = store.prs(project=args.project or None)
    for row in rows:
        print(pr_line(row))
    if not rows:
        print("no PRs recorded yet")


def deployments(store: CodingStore, args) -> None:
    rows = store.deployments(project=args.project or None)
    for row in rows:
        print(deployment_line(row))
    if not rows:
        print("no deployments recorded yet")


def pause(store: CodingStore, args) -> None:
    path = host.pause_file_path()
    if os.path.exists(path):
        print(f"already paused ({path})")
        return
    host.pause(f"paused by {os.path.basename(__file__)}")
    print(f"paused: ticks on this host stop until `resume` ({path})")


def resume(store: CodingStore, args) -> None:
    print("resumed: the next tick runs as usual" if host.unpause() else "not paused")


def status(store: CodingStore, args) -> None:
    enabled, reason = host.tick_enabled()
    print(f"ticking: {'on' if enabled else 'off. ' + reason}")
    lock = store.lock_holder()
    if lock is None:
        print("lock: free")
    else:
        expired = " (expired)" if lock["expires_at"] <= utc_now() else ""
        print(f"lock: held by {lock['owner']} until {lock['expires_at']}{expired}")
    projects = store.projects()
    for project in projects:
        open_prs = len(store.prs(project["slug"], status="open"))
        pending = len(store.deployments(project["slug"], status="pending"))
        print(f"{project['slug']}: {'enabled' if project['enabled'] else 'disabled'}, "
              f"{open_prs} open PR(s), {pending} pending deployment(s)")
        if project["last_error"]:
            print(f"  last error: {project['last_error']}")
    if not projects:
        print("no projects yet: add one with `project add`")


COMMANDS = {
    ("project", "add"): project_add, ("project", "list"): project_list, ("project", "set"): project_set,
    ("project", "enable"): project_enable, ("project", "disable"): project_disable,
    ("prs", None): prs, ("deployments", None): deployments,
    ("pause", None): pause, ("resume", None): resume, ("status", None): status,
}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Manage the coding graph's projects and look at what its ticks recorded.")
    sub = parser.add_subparsers(dest="command", required=True)

    project = sub.add_parser("project", help="Add, list and change projects.")
    actions = project.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="Add a project for the graph to work on.")
    add.add_argument("slug", help="OWNER/REPO")
    add.add_argument("--approver", required=True, help="The GitHub login whose review approves a PR.")
    add.add_argument("--auto-runs", action="store_true", help="Let E2B take ready issues by itself.")
    add.add_argument("--deploy", default=NO_DEPLOY, help=f"{', '.join(sorted(BACKENDS))} or {NO_DEPLOY} (default).")
    add.add_argument("--environment", default="", help="The GitHub environment a github_deployment reports to.")
    add.add_argument("--check", help="The project's check command (default: npm ci && npm run check).")
    actions.add_parser("list", help="Every project and its settings.")
    change_parser = actions.add_parser("set", help="Change a project's settings.")
    change_parser.add_argument("slug", help="OWNER/REPO")
    change_parser.add_argument("settings", nargs="+", metavar="KEY=VALUE")
    for name in ("enable", "disable"):
        actions.add_parser(name, help=f"{name.capitalize()} a project's ticks.").add_argument("slug", help="OWNER/REPO")

    for name, what in (("prs", "The agent PRs the graph watches."), ("deployments", "The deployments it asked for.")):
        sub.add_parser(name, help=what).add_argument("--project", default="", help="Only this OWNER/REPO.")
    sub.add_parser("pause", help="Stop this host's ticks until `resume`.")
    sub.add_parser("resume", help="Let this host tick again.")
    sub.add_parser("status", help="Whether ticking is on, the lock, and each project's state.")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        COMMANDS[(args.command, getattr(args, "action", None))](CodingStore(), args)
    except AdminError as e:
        print(f"⚠️  {e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"🛑 {args.command} failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
