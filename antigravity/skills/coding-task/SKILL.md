---
name: coding-task
description: >-
  Picks up a coding task from GitHub and turns it into a pull request, working as aoc-bot.
  Use when the user asks to pick up, work on or do a coding task or an agent:ready issue,
  or to fix an agent PR whose CI is red or whose review asked for changes, in the
  user's (cheungyang's) GitHub repositories.
---

# Coding task

Turn one GitHub issue labelled `agent:ready` into a pull request that passes the project's check. Or fix an aoc-bot PR whose CI is red or whose review asked for changes. You do the work in this session, and GitHub is the only hand-off: the NAS picks the PR up from there for CI, the owner's review, the merge and the deploy.

## Ground rules

- **`gh` on this Mac is signed in as aoc-bot**, so everything you do on GitHub is aoc-bot's. Every command below checks this first. If one says `gh` is signed in as someone else, stop and tell the user. Never switch `gh` accounts or sign in yourself.
- **Work leaves only through `$PY $CT ship`.** It refuses commits not made as aoc-bot, workflow edits, and anything the privacy check flags. A work clone's plain `git push` fails on purpose; don't change that.
- **Never** merge, approve or review a PR, close an issue, add `agent:ready`, or push to a default branch. Those belong to the owner and the graph.
- Don't edit `.github/workflows/`; that's the owner's. If the task needs a workflow change, say so in the report.
- Never print or copy a token. Never open, read or quote the user's notes in `~/pkm`.
- Keep the change to what the issue asks. No unrelated refactoring or reformatting.

## Setup

Every command below uses these two:

```bash
PY=~/aoc/.venv/bin/python
CT=~/.gemini/config/skills/coding-task/../../../scripts/coding_task.py
```

`CT` is aoc's `scripts/coding_task.py`, reached through this skill's link, so it is the copy in whichever checkout the skill is linked from. Each command runs in a fresh shell, so define both in each command.

Once per Mac: `brew install fnm`, which switches Node versions per project. `workspace` says if it's missing.

## 1. Find the work

```bash
$PY $CT list
```

It lists the ready issues, oldest first, with their blockers. It also lists agent PRs, marking those that need a fix with 🔧, and whether each repository's default branch is green.

- If the user named an issue or a PR, take that one.
- Otherwise prefer a PR that needs a fix, then the oldest issue that isn't blocked. If the choice isn't obvious, ask the user.
- If a default branch is red, work only on the issue that fixes it. If there is no such issue, tell the user.

## 2. Claim it (issues only)

```bash
$PY $CT claim OWNER/REPO#N
```

If it refuses, pick something else. Don't work around a refusal.

## 3. Set up the workspace

```bash
$PY $CT workspace OWNER/REPO#N          # an issue
$PY $CT workspace OWNER/REPO --pr N     # a fix round on an agent PR
```

It prints the clone (`~/aoc-work/<repo>`), the branch, the pinned runtime and the check command. Run everything that follows inside the clone.

## 4. Understand the task, then run the check first

- Read the task:
  - An issue: `gh issue view N -R OWNER/REPO --comments`
  - A fix round, the review: `gh pr view N -R OWNER/REPO --comments` and `gh api repos/OWNER/REPO/pulls/N/comments`
  - A fix round, the failing CI: `gh pr checks N -R OWNER/REPO`, then `gh run view RUN_ID -R OWNER/REPO --log-failed`
- Read `AGENTS.md`, then the code the task touches.
- Run every Node command through `$PY $CT node`, which switches to the version in `.nvmrc`: `$PY $CT node node --version`, `$PY $CT node npm ci`, `$PY $CT node npm run check`.
- Run the check **before** changing anything, and note what already fails. If it fails for a reason the issue doesn't cover, such as the environment, stop and tell the user.

## 5. Implement

- Make the change. Add or update tests for any behaviour you change.
- Run the check until it passes.
- If three attempts at the same failure don't fix it, stop. Give the claim back with what failed and what you tried, then report: `$PY $CT release OWNER/REPO#N "REASON"`
- Commit with clear messages. The clone commits as aoc-bot; don't change `user.name` or `user.email`.

## 6. Ship

Write the PR description to a file outside the clone, such as `/tmp/pr-N.md`. Say what changed and why, how each acceptance criterion is met, and paste the last lines of the passing check. Keep it factual: nothing about the user, their notes or this conversation.

```bash
$PY $CT ship ~/aoc-work/REPO --issue N --title "TITLE" --body-file /tmp/pr-N.md      # opens the PR
$PY $CT ship ~/aoc-work/REPO --pr N --comment-file /tmp/fix-N.md                   # a fix round
```

A fix round's comment says what changed in response to the review or the CI failure. If `ship` refuses, fix what it names and run it again. Never get around it.

## 7. Report

Tell the user:

- the PR link;
- what changed, in a few lines;
- the check's result, with its last lines;
- anything that deserves a close look in review.

Then stop. The owner reviews, and the graph merges.
