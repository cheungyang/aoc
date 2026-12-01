"""What one coding tick carries, and the shapes of what it reads.

Durable state isn't in a tick's state: it lives in coding.db
(core/storage/coding_store.py, one `Project` row per project) and on GitHub.
The state holds what the nodes share during one tick, and the lines they
report, which LangGraph adds up across the nodes (`report`).

`PullRequest`, `Review` and `CheckRun` are GitHub's answers as utils/github.py
reduces them: the client returns these and nothing else, so a test's fake
client only has to produce them.
"""
import operator
from typing import Annotated, Any, List, Optional, TypedDict


class Project(TypedDict):
    """A `projects` row of coding.db (core/storage/schemas/coding.sql)."""
    slug: str                    # owner/repo on GitHub
    name: str                    # how reports name it
    enabled: int
    auto_runs: int
    approver: str                # the GitHub login whose review counts
    push_identity: str           # the account the graph acts as, e.g. aoc-bot
    check_command: str
    deploy_backend: str          # github_pages | github_deployment | none
    deploy_environment: str
    max_concurrent_runs: int
    last_error: Optional[str]
    last_error_at: Optional[str]
    created_at: str
    updated_at: str


class PullRequest(TypedDict):
    number: int
    title: str
    url: str
    state: str                   # OPEN | CLOSED | MERGED
    author: str                  # login
    branch: str                  # head branch
    head_sha: str
    body: str
    draft: bool
    issues: List[int]            # the issues it closes, in its own repository
    merged_sha: str              # "" unless merged
    merged_by: str               # login; "" unless merged


class Review(TypedDict):
    id: int
    login: str
    state: str                   # APPROVED | CHANGES_REQUESTED | COMMENTED | DISMISSED | PENDING
    commit_id: str               # the commit it reviewed


class CheckRun(TypedDict):
    id: int
    name: str
    status: str                  # queued | in_progress | completed
    conclusion: str              # success | failure | cancelled | ...; "" until completed
    url: str
    app: str                     # the slug of the GitHub App that posted it, e.g. github-actions


class CodingState(TypedDict, total=False):
    slug: str                    # the project this tick is for, as owner/repo
    db_path: str                 # coding.db; "" for Config().coding_db_path
    dry_run: bool                # the client records GitHub writes instead of making them
    github: Any                  # the GitHub client (utils/github.py); the scheduler makes it unless given one
    project: Project             # the project's row, loaded by the scheduler
    report: Annotated[List[str], operator.add]  # the lines the tick posts: each node's, added up
