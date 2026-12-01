# software-planner: how its code works

## coding_attention

The scan behind the `coding-queue-triage` schedule. It reads `coding.db`,
where the coding graph's ticks record what they find, and wakes Elephant only
when the graph needs a person. It runs only on the host that ticks: coding.db
is that host's own.

What needs Elephant, by kind:

- `tick_failed`: an enabled project's tick fails: no token, GitHub
  unreachable. The tick records it as the project's `last_error`, with
  `last_error_at`, and clears it after a tick that works.
- `merge_refused`: GitHub refused to merge a PR the approver approved and
  whose `check` is green. The PR stays open, and its `last_reported` starts
  with `merge-failed:`.
- `needs_human`: a PR handed to a person.
- `deploy_failed`: the project's latest deployment failed, or wasn't live
  within 30 minutes of its merge. A later merge's deployment supersedes it.

PRs waiting for CI or for the approver's review never wake him: the tick
reports those in #software-dev itself.

Each item has an event time: when it happened. It's new when that's later
than Elephant's last successful check. The scan fires only for new items, so a
handled item never wakes him twice. A turn that failed leaves its items new
for the next run.

A failing tick dates from when the tick recorded it:

```python
>>> from agents.software_planner.lib.coding_queue import attention_items
>>> project = {"slug": "example/recipe-box", "enabled": 1,
...            "last_error": "recipe-box: the tick failed: no token", "last_error_at": "2026-11-18T10:00:00Z"}
>>> [failing] = attention_items([project], prs=[], deployments=[])
>>> failing.kind, failing.name, failing.event_at
('tick_failed', 'example/recipe-box', 1794996000.0)
>>> failing.is_new(last_success_at=1794992400.0), failing.is_new(last_success_at=1794999600.0)
(True, False)
```

A PR's item dates from when the tick said it (`reported_at`), and names the
PR:

```python
>>> refused = {"project": "example/recipe-box", "number": 6, "status": "open", "title": "Show the list",
...            "url": "https://github.com/example/recipe-box/pull/6", "last_reported": "merge-failed:4f2a9c1",
...            "reported_at": "2026-11-18T11:00:00Z", "updated_at": "2026-11-18T11:55:00Z"}
>>> [merge] = attention_items([], prs=[refused], deployments=[])
>>> merge.kind, merge.name, merge.event_at
('merge_refused', 'example/recipe-box#6', 1794999600.0)
```

Only a project's latest deployment counts: once a later merge's deployment
exists, an earlier failure is history.

```python
>>> failed = {"project": "example/recipe-box", "sha": "4f2a9c1" + "0" * 33, "pr": 6, "status": "failed",
...           "started_at": "2026-11-18T09:00:00Z", "finished_at": "2026-11-18T09:30:00Z",
...           "detail": "not live 30 minutes after the merge"}
>>> [deploy] = attention_items([], prs=[], deployments=[failed])
>>> deploy.kind, deploy.details(now=1795003200.0)
('deploy_failed', ['the deployment of 4f2a9c1 failed 2 h ago:', 'not live 30 minutes after the merge'])
>>> later = dict(failed, sha="9b1e7d2" + "0" * 33, pr=7, status="pending", started_at="2026-11-18T11:00:00Z")
>>> attention_items([], prs=[], deployments=[failed, later])
[]
```

The findings carry each new item in full, then the still-open ones in a line
each:

```python
>>> from agents.software_planner.lib.coding_queue import findings
>>> print(findings([merge], [failing], now=1795003200.0))
New since your last check (1):
1. example/recipe-box#6 · merge_refused
   GitHub refused to merge "Show the list" 1 h ago, though it's approved and green
   PR: https://github.com/example/recipe-box/pull/6
<BLANKLINE>
Still open from before (1):
- example/recipe-box · tick_failed · 2 h ago: recipe-box: the tick failed: no token
```

A coding.db that can't be read fails the check. The scheduler posts that in
#software-dev, once per issue per day.
