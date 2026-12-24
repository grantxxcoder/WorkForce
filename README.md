# Work Force

A governed virtual workforce of AI agents. Tasks go on a board; named agents with
tightly limited permissions pick them up, do the work in an isolated git worktree,
and hand it back as a pull request.

The full design spec lives in the "Work force" Claude project as `design-spec.md`.
First-time setup on Ubuntu is in [docs/setup-ubuntu.md](docs/setup-ubuntu.md).

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Board, data model, one worker from task to pull request | done |
| 2a | Captain, Team Leads, chain of command, memory files, QA and Lead review | done |
| 2b | Sandbox, package approval, Python projects, machine profile, run queue, factory, internet for research roles | done |
| 3 | Discord: Captain chat, escalation, approvals, quiet hours | done |
| 4 | Budgets, caps, kill switch, GitHub Issues mirror | planned |
| 5 | 3D office view | done |
| 6 | Meetings by voice | planned |

## How work flows

```
owner --directive--> Captain --brief--> Team Lead --tasks--> workers
owner <--question--- Captain <--------- Team Lead <--------- workers   (one level at a time)
```

1. You tell the Captain what you want (`workforce tell "..."`), or brief a Lead directly.
2. The Captain writes a brief for each team that is needed. Each Lead breaks its brief
   into small tasks and assigns them.
3. A worker does each task in its own worktree and opens a pull request.
4. QA reviews the change, then the Lead gives final approval. Either can send it back
   with feedback; the worker then continues on the same branch.
5. The task waits for your sign-off. You merge the pull request and mark it done.

```
backlog -> ready -> in_progress -> in_qa -> in_lead_review -> awaiting_signoff -> done
              ^          |           |             |                  |
              |          v           +-------------+------------------+
              +------ blocked            changes requested: back to ready
```

### Questions

Anyone who is unsure asks exactly one level up and never guesses. The superior either
answers or passes the question up again, word for word: it may attach one short note,
marked as its own, but can never rewrite what was asked. Only what the Captain cannot
settle reaches you (`workforce inbox`, then `workforce answer <id> "..."`). Your answer
is relayed back down unchanged, and the blocked work resumes by itself.

### Transcripts

Every agent run is recorded: who ran, what it was asked and exactly what it replied.
Read it with `workforce log`, or watch live with `workforce log --follow`.

### The office

`/office` is a live 3D view: a themed, furnished low-poly room per team and an office for
the Captain, joined by a corridor. Working agents sit at lit screens; idle ones drift to
the sofa, the coffee machine or the room's fun item. Each room has a task board on the
wall whose cards slide between columns, and the Captain's office adds a spend gauge, a
whiteboard with the latest request and a beacon for anything waiting on the owner.
It is view-only apart from themes, works on a phone, and bundles three.js so nothing is
loaded from the internet.

### Flows

The Flows page in the office shows how work travels through a workspace's teams, as
ordered lists you can edit and save. You can set a workspace default, and any team can
follow it or have its own. It has four tabs:

- **How a request comes in:** who receives your requests (the Captain or a team's Lead),
  who looks at a request before the Lead plans it, how many tasks a plan may have, whether
  you approve the plan, and how tasks are handed out.
- **How a task travels:** the steps a task goes through, with extra steps that do a part
  or check it, placed before your sign-off. You can reorder or remove them.
- **How a question travels:** who a stuck agent asks first, who may answer which kind of
  question, and how you hear about what nobody else could answer.
- **Who hands work to whom:** who the Lead gives tasks to and which teams the Captain gives
  requests to. The other lines are only shown here, with a button to change them on their tab.

On the task tab, work already on its way finishes on the path it started on, so a change
affects only work that starts afterwards. The page says this only on that tab, so don't
assume it for the other three.

### Discord

The owner can do everything from a private Discord conversation with the bot: send a
plain message to give the Captain work, reply to a question to answer it, and use
commands such as `!status`, `!ask`, `!approve` and `!pause` (see `!help`). The bot polls
over HTTPS, so nothing is exposed to the internet, and it obeys only the owner's user id. Notifications
are held outside 07:00 to 16:00 UK time; replies to the owner's own messages are not.

### Memory

Every agent and every team has a notes file under `data/memory/`. Agents add to it
through the `notes` and `team_notes` fields of their reply, and the notes are included
the next time they run.

Notes are for lasting preferences, decisions and conventions only, never for what a
repository contains or the state of a task. Each note records which job it came from,
at most two short ones are kept per run, and agents are told that notes are unverified
and that anything they can read now wins. Review or clear them with `workforce memory`.

When a file grows too large, or is cleared, the whole file is first copied to a dated
archive beside it, so nothing is ever lost.

## Governance

Rules are enforced in code, not left to the prompt:

- **Tools:** an agent only has the tools its role lists, and only tools whose path
  arguments can be checked are accepted at all (`Read`, `Glob`, `Grep`, `Edit`, `Write`).
- **Paths:** every tool call is checked before it runs. Nothing outside the worktree
  can be read or written, and writes must match the role's `write_scope`.
- **Read-only roles:** the Captain has no tools; Leads and QA can read but never write.
- **Second check:** after a worker's run, any changed file outside `write_scope` causes
  the whole change to be discarded.
- **Chain of command:** work is delegated only to the level directly below, questions
  go only to the level directly above, and nobody reviews their own work.
- **No invented facts:** every agent is told which tools it has and that it may report
  only what it actually saw. Questions and answers travel between levels word for word,
  so nobody can embellish them on the way.
- **Reviewers only review:** a Lead cannot assign tasks to a reviewer; review is automatic.
- **Fixed reply schemas:** every run must return one of five structures (work report,
  verdict, answer, Lead plan, Captain plan), enforced as the model's output format and
  validated again on arrival. See `agents/protocol.py`.
- **Limited retries:** a blocked task can be retried at most three times.
- **No endless loops:** work sent back three times stops and asks for a decision; a plan
  or review that cannot be used fails visibly in your inbox instead of being retried.
- **Cost:** every run is capped by its role's `task_budget_usd` and `max_turns`, and
  agents only run when there is work for them.
- **Audit:** every board change and run is recorded in `taskevent`.
- **Merging:** agents never push to the default branch; all work arrives as a pull request.

## Layout

```
src/workforce/
  models.py          tables: project, team, role, agent, task, directive, brief, question
  board/service.py   task state machine and audit log
  chain.py           chain of command: who asks whom, and how answers come back
  memory.py          notes files with archiving
  owner.py           what the owner can do: direct, answer, inbox
  chat/commands.py   the owner's commands
  discord/           bot loop and Discord client
  sandbox/           where agents' checks run; installing dependencies
  packages/          package requests: facts from npm, approval, the installer service
  training/          incidents, Coach drills, retraining, standards
  fitness/           the fitness test and its practice project
  style.py           how agents write to the owner
  notifications.py   what to tell the owner, and when it may be sent
  status.py          plain-text picture of the workforce
  office.py          what the office view shows
  office_static/     the office page: office.js (scene), props.js (furniture), kit.js
                     (drawing helpers); three.js is bundled under vendor/
  workflows/         planning, execution, review, answering (one module each)
  dispatcher.py      starts pending jobs: capped, and one per agent at a time
  agents/            policy (enforcement), prompts, reply protocol, Agent SDK runner
  workspace/git.py   clones, worktrees, commit, push
  github/            App or token auth, pull requests
  api/, cli.py       HTTP API and the `workforce` command
```

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -c constraints.txt -e ".[dev]"
pytest && ruff check . && ruff format --check . && mypy src
```
