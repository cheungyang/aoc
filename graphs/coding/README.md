# Coding

The coding graph is the NAS side of the coding pipeline. Work starts as a GitHub issue labelled `agent:ready` and comes back as a pull request opened by aoc-bot. For now (chunk 3a) the PR comes from the Mac's `coding-task` skill. From there the graph takes over: it waits for the repository's CI and for the approver's review, squash-merges, and follows the deploy until the change is live. The approver's GitHub review is the only manual step.

It replaced the manifest-driven graph (`build_request.json`) that was here before. It keeps that graph's deployers (`utils/deploy/`), its sandbox runners (`utils/sandbox/`) and the push identity in `core/git/identity.py`.

## A tick

`scripts/coding_tick.py` is a script-executor script, run every five minutes (`coding-tick` in `agents/script-executor/agent.json`). With no enabled project in `coding.db`, its `has_work()` says no and nothing runs. Otherwise:

1. It takes the tick lock in `coding.db`. While another tick holds it, this one exits quietly. A lock whose tick died expires after 10 minutes.
2. It runs the graph once per enabled project:

   ```mermaid
   flowchart LR
       START([START]) --> scheduler{{scheduler}} --> deploy{{deploy}} --> watch{{watch}} --> END([END])
   ```

   - **scheduler** loads the project's row and a GitHub client that acts as its push identity (`utils/github.py`).
   - **deploy** asks the project's deployer where each pending deployment has got to. Live: it reports the URL and posts it on the PR. Failed, or not live within 30 minutes: it reports why.
   - **watch** goes through every open PR by the push identity. CI is the `check` run GitHub Actions posted on the PR's head commit; a `check` run from any other app doesn't count. Approval is the approver's latest decisive review (approved, changes requested or dismissed) being an approval of that same commit. Labels and `/approve` comments don't count, and neither does anyone else's review.
     - Approved and green: squash-merge, but only at that commit. Then delete the branch and ask for a deployment.
     - Red CI, changes requested, or green and waiting for a review: reported. Fix rounds come in 3b.
     - A draft is never merged.
     - Merged by someone else: recorded like a merge.
     - Closed without merging: `agent:working` comes off its issue.
3. It prints what changed, one line per event, starting with the project's name:

   ```
   french-learning-cards: merged #6 "Show progress through the deck", deploying
   french-learning-cards: deployed https://cheungyang.github.io/french-learning-cards/ (#6)
   ```

   Each state is said once (`prs.last_reported`), and a tick that changed nothing prints nothing. A project whose tick fails is reported once until the failure changes (`projects.last_error`). The other projects still get their tick.

The lock is released at the end, even after a failure. Everything that outlives a tick is in `coding.db` (`core/storage/coding_store.py`) and on GitHub. Elephant's `coding_attention` scan reads it too, and wakes him when a tick fails, a merge is refused, a PR needs a person or a deploy fails.

## Adding a project

The repository needs CI with a GitHub Actions job named `check`, and `main` protected so that `check` must pass and an approving review is needed. aoc-bot needs write access to it, and its token in `github_bot_token` (or `AOC_BOT_TOKEN_FILE`). Then, on the NAS:

```bash
scripts/coding_admin.py project add cheungyang/french-learning-cards --approver cheungyang --deploy github_pages
scripts/coding_tick.py --project cheungyang/french-learning-cards --dry-run
```

The dry run reads GitHub and `coding.db` and prints what a tick would post and do, writing nothing. `coding_admin.py` also lists and changes projects (`project list`, `project set SLUG KEY=VALUE`, `project enable` and `disable`). It shows what the ticks recorded (`prs`, `deployments`, `status`), and stops and restarts ticking on the host (`pause`, `resume`: the pause file `sessions/coding_tick.paused`). `CODING_TICK_ENABLED=0` turns ticking off on a host for good. `scripts/coding_deploy_setup.py --project` sets up GitHub Pages and records the project's deploy backend.
