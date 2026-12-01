"""The coding graph's state in coding.db: projects, the agent PRs it watches, deployments and the tick lock.

graphs/coding reads and writes it on every tick, and scripts/coding_admin.py
manages the projects; nothing else writes it. Elephant's coding_attention scan
and tools/graph_status.py read it. The schema is
core/storage/schemas/coding.sql. Times are ISO-8601 UTC text (`utc_now`), which
compare as text, so a lock's expiry and a deployment's age are plain
comparisons.

The tick lock is one row. `acquire_lock` takes it in one write transaction
(BEGIN IMMEDIATE) when it is free, expired or already the caller's, and
`release_lock` frees it only for its owner: a tick that dies holding it leaves
it to expire.
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.config.settings import Config
from core.storage.base import WAL_PRAGMAS, Store

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# How long the lock holds without being renewed. The tick renews it before each
# project, so only a tick stuck on one project for this long loses it.
LOCK_TTL_S = 10 * 60


def utc_now() -> str:
    """Now, as coding.db writes times: 2026-11-18T17:53:21Z."""
    return datetime.now(timezone.utc).strftime(TIME_FORMAT)


def parse_utc(text: str) -> datetime:
    """A time coding.db wrote, as an aware datetime."""
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=timezone.utc)


def _where(**conditions: Any) -> Optional[Dict[str, Any]]:
    """The conditions that were given: None matches everything."""
    return {column: value for column, value in conditions.items() if value is not None} or None


class CodingStore(Store):
    schema = ("coding",)
    pragmas = WAL_PRAGMAS

    def default_path(self) -> str:
        return Config().coding_db_path

    def copy_to(self, path: str) -> "CodingStore":
        """A copy of the file at `path`, for a dry run to write to: this one is only read."""
        with self.read_only() as conn:
            target = sqlite3.connect(path)
            try:
                conn.backup(target)
            finally:
                target.close()
        return CodingStore(path)

    # -- projects --------------------------------------------------------------

    def add_project(self, slug: str, approver: str, now: Optional[str] = None, **settings: Any) -> None:
        """Adds a project, named after its repository unless `settings` names it.
        sqlite3.IntegrityError if it is there already."""
        now = now or utc_now()
        self.insert("projects", {"slug": slug, "name": slug.split("/")[-1], "approver": approver, **settings,
                                 "created_at": now, "updated_at": now})

    def project(self, slug: str) -> Optional[Dict[str, Any]]:
        row = self.select_one("projects", {"slug": slug})
        return dict(row) if row else None

    def projects(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        where = {"enabled": 1} if enabled_only else None
        return [dict(row) for row in self.select("projects", where, order_by="slug")]

    def update_project(self, slug: str, now: Optional[str] = None, **settings: Any) -> bool:
        """Changes the project's settings; True if it was there."""
        return self.update("projects", {**settings, "updated_at": now or utc_now()}, {"slug": slug}) > 0

    def record_error(self, slug: str, error: Optional[str], now: Optional[str] = None) -> bool:
        """Notes the project's tick failure and when, or None after a tick that worked. True when
        it differs from the one noted before: report a failure then, and not again."""
        with self.connect() as conn:
            row = self.select_one("projects", {"slug": slug}, columns=("last_error",), conn=conn)
            if row is None or row["last_error"] == error:
                return False
            noted_at = (now or utc_now()) if error else None
            self.update("projects", {"last_error": error, "last_error_at": noted_at}, {"slug": slug}, conn=conn)
        return True

    # -- PRs -------------------------------------------------------------------

    def pr(self, project: str, number: int) -> Optional[Dict[str, Any]]:
        row = self.select_one("prs", {"project": project, "number": number})
        return dict(row) if row else None

    def prs(self, project: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        return [dict(row) for row in
                self.select("prs", _where(project=project, status=status), order_by="project, number")]

    def save_pr(self, project: str, number: int, now: Optional[str] = None, **values: Any) -> None:
        """Adds the PR's row, or sets `values` on the one there. The tick passes `last_reported`
        only when it posts a new state, which stamps `reported_at`."""
        now = now or utc_now()
        reported = {"reported_at": now} if "last_reported" in values else {}
        self.upsert("prs", {"project": project, "number": number, **values, **reported, "updated_at": now},
                    ("project", "number"))

    # -- deployments -----------------------------------------------------------

    def add_deployment(self, project: str, sha: str, pr: Optional[int] = None, now: Optional[str] = None) -> bool:
        """Asks for `sha` to be deployed; False if it was asked for already."""
        row = {"project": project, "sha": sha, "pr": pr, "status": "pending", "started_at": now or utc_now()}
        return self.insert("deployments", row, or_="IGNORE") is not None

    def deployments(self, project: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        return [dict(row) for row in
                self.select("deployments", _where(project=project, status=status), order_by="started_at, sha")]

    def note_deployment(self, project: str, sha: str, detail: Optional[str]) -> None:
        """Keeps the deployer's latest word on a deployment still pending."""
        self.update("deployments", {"detail": detail}, {"project": project, "sha": sha})

    def finish_deployment(self, project: str, sha: str, status: str, url: Optional[str] = None,
                          detail: Optional[str] = None, now: Optional[str] = None) -> None:
        """Settles a deployment: `deployed` or `failed`."""
        self.update("deployments", {"status": status, "url": url, "detail": detail, "finished_at": now or utc_now()},
                    {"project": project, "sha": sha})

    # -- the tick lock ---------------------------------------------------------

    def acquire_lock(self, owner: str, ttl_s: int = LOCK_TTL_S, now: Optional[str] = None) -> bool:
        """Takes the tick lock for `ttl_s` seconds if it is free, expired or already `owner`'s
        (which extends it); False while another owner holds it."""
        now = now or utc_now()
        expires_at = (parse_utc(now) + timedelta(seconds=ttl_s)).strftime(TIME_FORMAT)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            held = self.select_one("tick_lock", {"id": 1}, conn=conn)
            if held and held["owner"] != owner and held["expires_at"] > now:
                return False
            self.upsert("tick_lock", {"id": 1, "owner": owner, "expires_at": expires_at}, "id", conn=conn)
        return True

    def release_lock(self, owner: str) -> bool:
        """Frees the lock if `owner` holds it; True if it did."""
        return self.delete("tick_lock", {"id": 1, "owner": owner}) > 0

    def lock_holder(self) -> Optional[Dict[str, Any]]:
        """The lock's row (owner, expires_at), expired or not; None when it is free."""
        row = self.select_one("tick_lock", {"id": 1})
        return dict(row) if row else None
