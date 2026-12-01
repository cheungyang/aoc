-- The coding graph's state (core/storage/coding_store.py), in coding.db: the
-- projects it works on, the agent PRs it watches, the deployments of what was
-- merged, and the lock that stops two ticks overlapping. Only graphs/coding and
-- scripts/coding_admin.py write it. Times are ISO-8601 UTC text
-- (2026-11-18T17:53:21Z), so they compare as text.
CREATE TABLE IF NOT EXISTS projects (
    slug TEXT PRIMARY KEY,                           -- owner/repo on GitHub
    name TEXT NOT NULL,                              -- how the tick's reports name it
    enabled INTEGER NOT NULL DEFAULT 1,
    auto_runs INTEGER NOT NULL DEFAULT 0,            -- E2B takes ready issues by itself
    approver TEXT NOT NULL,                          -- the GitHub login whose review counts
    push_identity TEXT NOT NULL DEFAULT 'aoc-bot',   -- the account the graph acts as
    check_command TEXT NOT NULL DEFAULT 'npm ci && npm run check',
    deploy_backend TEXT NOT NULL DEFAULT 'none',     -- github_pages | github_deployment | none
    deploy_environment TEXT NOT NULL DEFAULT '',     -- the GitHub environment a github_deployment reports to
    max_concurrent_runs INTEGER NOT NULL DEFAULT 1,
    last_error TEXT,                                 -- the failure the tick last reported, so it's said once
    last_error_at TEXT,                              -- when it reported it
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- One row per agent PR: `ci_state` is the `check` run on head_sha (green, red,
-- pending or missing), `review_state` the approver's latest review (approved,
-- changes_requested or none), and `last_reported` the state the tick last
-- posted (e.g. waiting:<sha>), so each is posted once, and `reported_at` when.
CREATE TABLE IF NOT EXISTS prs (
    project TEXT NOT NULL,                           -- projects.slug
    number INTEGER NOT NULL,
    issue INTEGER,                                   -- the issue it closes, if it names one
    branch TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'unknown' CHECK(origin IN ('mac', 'e2b', 'unknown')),
    head_sha TEXT NOT NULL DEFAULT '',
    ci_state TEXT NOT NULL DEFAULT '',
    review_state TEXT NOT NULL DEFAULT '',
    ci_fix_rounds INTEGER NOT NULL DEFAULT 0,
    review_fix_rounds INTEGER NOT NULL DEFAULT 0,
    last_reported TEXT NOT NULL DEFAULT '',
    reported_at TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'merged', 'closed', 'needs_human')),
    merged_sha TEXT,
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project, number)
);

-- One row per merged commit of a project with a deploy backend.
CREATE TABLE IF NOT EXISTS deployments (
    project TEXT NOT NULL,
    sha TEXT NOT NULL,                               -- the merge commit that should go live
    pr INTEGER,                                      -- the PR that merged it
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'deployed', 'failed')),
    url TEXT,
    started_at TEXT NOT NULL,                        -- when it was merged; the timeout counts from here
    finished_at TEXT,
    detail TEXT,                                     -- the deployer's latest word on it
    PRIMARY KEY (project, sha)
);

-- The one row a running tick holds; it is free once released or expired.
CREATE TABLE IF NOT EXISTS tick_lock (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    owner TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
