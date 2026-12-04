# Work Force

A governed virtual workforce of AI agents. Tasks go on a board; named agents with
tightly limited permissions pick them up, do the work in an isolated git worktree,
and hand it back as a pull request.

The full design spec lives in the "Work force" Claude project as `design-spec.md`.
First-time setup on Ubuntu is in [docs/setup-ubuntu.md](docs/setup-ubuntu.md).

## Status: phase 1

| Phase | Scope | State |
|---|---|---|
| 1 | Board, data model, one worker from task to pull request | this release |
| 2 | Captain, Team Leads, chain of command, memory files, package approval | planned |
| 3 | Telegram: Captain chat, escalation, approvals, quiet hours | planned |
| 4 | Budgets, caps, kill switch, GitHub Issues mirror | planned |
| 5 | 3D office view | planned |
| 6 | Meetings by voice | planned |

## How a task flows

```
backlog -> ready -> in_progress -> in_review -> done
                        |              |
                        v              v
                     blocked ------> ready   (retry or changes requested)
```

1. You add a task, assign it to an agent and mark it `ready`.
2. The dispatcher (a database poll, never a model call) claims it and starts the agent.
3. The agent works in its own worktree on branch `wf/<agent>/task-<id>-<title>`.
4. On success the branch is pushed, a pull request is opened and the task moves to
   `in_review`. Otherwise the task is `blocked` with the reason recorded, and nothing
   is pushed.

## Governance

Rules are enforced in code, not left to the prompt:

- **Tools:** an agent only has the tools its role lists, and only tools whose path
  arguments can be checked are accepted at all (`Read`, `Glob`, `Grep`, `Edit`, `Write`).
- **Paths:** every tool call is checked before it runs. Nothing outside the worktree
  can be read or written, and writes must match the role's `write_scope`.
- **Second check:** after the run, any changed file outside `write_scope` causes the
  whole change to be discarded.
- **Cost:** each run is capped by the role's `task_budget_usd` and `max_turns`.
- **Audit:** every board change and run is recorded in `taskevent`.
- **Merging:** agents never push to the default branch; all work arrives as a pull request.

## Layout

```
src/workforce/
  models.py          tables: project, team, role, agent, task, taskevent
  board/service.py   task state machine and audit log
  api/               FastAPI board API
  agents/            policy (enforcement), prompts, Claude Agent SDK runner
  workspace/git.py   clones, worktrees, commit, push
  github/            App or token auth, pull requests
  worker.py          one task, start to pull request
  dispatcher.py      starts ready tasks, up to the running-agent cap
  seed.py, cli.py    configuration loading and the `workforce` command
```

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest && ruff check . && ruff format --check . && mypy src
```
