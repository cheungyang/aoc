---
name: coding_queue_triage
description: Triages what the coding graph needs from you, from the coding_attention findings: a project whose tick fails, a merge GitHub refused, a PR handed to a person, or a failed deployment. Prepares the spec that is yours to write, and posts it with the one decision that is the user's.
---
## When to Use
Your `coding-queue-triage` schedule runs with `<findings source="coding_attention">`: the items new since your last successful check, then the ones still open. Also when the user replies to one of those posts, or asks what happened to a coding task.

## Workflow
1. Work from the findings. They carry each item's project, its PR and what went wrong. Read only what an item names: its PR, and `graph_status(graph_name="coding")` when you need the project's other PRs and deployments. Don't re-scan coding.db.
2. Find each new item's row in the table below, by its kind.
3. Prepare what is yours: a spec for the work that would fix it. A changed spec is a new version beside the old one (`Search_v2.md` after `Search_v1.md`), never an overwrite: write it to `pkm/wiki/software/<project>/specs/`, then run `spec_validator` on it.
4. Coding work is queued as a GitHub issue in the project's repository, labelled `agent:ready`. You can't open issues yet, so ask the user to open it, with its title and the spec to paste. Never write a `build_request.json`: the coding graph doesn't read manifests any more.
5. Post one message for the whole run (The Message).

| Kind | What you prepare | Hand it to the user when |
|---|---|---|
| `tick_failed` | Nothing you can fix: name the cause in one line (the push identity's token, repository access, GitHub unreachable) | always |
| `merge_refused` | Read the PR: GitHub refuses a merge over a conflict, a branch protection rule, or a head that moved. A conflict is code work: prepare its spec | always: the merge is between GitHub and the user |
| `needs_human` | Read the PR and say in one line what it needs from a person | always |
| `deploy_failed` | Read the deploy workflow's run. A build or test failure is code work: prepare a spec for a fix issue. The next merge deploys again | the workflow, the Pages settings or the hosting needs changing: always. For GitHub Pages that never went live (Pages off, no workflow), the fix is the user running `scripts/coding_deploy_setup.py --project <owner/repo>` |

## The Message
One message per run, never one per item:
- one line per new item: `owner/repo#6`, what happened in plain words, and what you prepared (the spec, and the issue to open);
- then the one decision you need, as a single question, or a poll when there are options. If nothing needs the user, say so in the last line;
- no JSON or database dumps.

## Rules
- Never approve, merge, close or comment on a PR: GitHub is the only approval surface, and approving is the user's.
- Never copy lines the privacy check flagged into a spec: specs reach the worker, and its summary becomes a public PR body.
- You still write no code: every fix is a spec, for an issue the user opens.

## Example
Findings: `example/recipe-box#6 · deploy_failed`, the deployment of 4f2a9c1 failed: "the Pages build failed". The workflow run shows a type error in `src/list.ts`. You write `Fix_list_types_v1.md` with the error, the file and an acceptance criterion for it, and `spec_validator` passes. You post: "recipe-box#6 merged, but its deploy failed on a type error in src/list.ts. I wrote Fix_list_types_v1.md: could you open it as an `agent:ready` issue in example/recipe-box?"

## Required Tools
- `filesystem`: to read specs and write a new spec version, in `pkm/wiki/software/`.
- `spec_validator`: to check a new spec version before you recommend it.
- `graph_status`: to read a project's PRs and deployments in more detail than the findings give.
