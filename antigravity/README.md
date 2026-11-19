# Antigravity customizations

Skills for the Antigravity sessions on the Mac. aoc's own agents don't load anything from here: their skills live in `skills/`.

## coding-task

Turns an `agent:ready` GitHub issue into a pull request, working as aoc-bot. It can also fix an agent PR whose CI is red or whose review asked for changes. The skill is [SKILL.md](skills/coding-task/SKILL.md). Its commands are in [scripts/coding_task.py](../scripts/coding_task.py), and its privacy check is [scripts/privacy_scan.py](../scripts/privacy_scan.py).

One-time setup on the Mac:

```bash
gh auth login --with-token < ~/aoc/github_bot_token   # makes aoc-bot gh's active account
mkdir -p ~/.gemini/config/skills
ln -sfn ~/aoc/antigravity/skills/coding-task ~/.gemini/config/skills/coding-task
brew install fnm
```

- **`gh` as aoc-bot:** every command checks that `gh`'s active account is aoc-bot before it touches GitHub, and git pushes with `gh`'s credential. For admin work as yourself, use github.com or `gh auth switch`, then switch back.
- **The link:** Antigravity loads the skill from this repository, so edits here reach every new session. A `~/.gemini/config/skills.json` entry pointing here wasn't picked up, but the link is. While the skill is on a branch in a worktree, link the worktree's copy instead, for example `~/aoc/.worktrees/coding-v2/antigravity/skills/coding-task`.

Then ask any new Antigravity session to "pick up a coding task".
