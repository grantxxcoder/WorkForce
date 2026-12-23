"""A team's flow: how work travels through the team, written down and kept by code.

Every task goes the same way at its core:

    the work  ->  QA  ->  the Lead  ->  you

and a team can add its own steps at three points along it:

    after the work   (before QA)          e.g. a Tester writes tests for it
    after QA         (before the Lead)    e.g. a Security reviewer looks it over
    before sign-off  (after the Lead)     e.g. a Documenter brings the docs up to date

A step is done by someone on the team with the step's role, on the same branch and pull
request as the work. It is a small task of its own, linked to the work it belongs to;
when it is finished the work carries on along the flow. If the work is sent back, its
steps are done again the next time round. Nothing here costs a token: code decides who
does what and when.
"""

import json
import re
from typing import Any

from sqlmodel import Session, col, select

from workforce.board.service import Board, BoardError
from workforce.models import Agent, Role, Task, TaskStatus, Team, pk

S = TaskStatus

AFTER_WORK, AFTER_QA, BEFORE_SIGNOFF = "after_work", "after_qa", "before_signoff"
POINTS = {
    AFTER_WORK: "After the work, before QA",
    AFTER_QA: "After QA, before the Lead",
    BEFORE_SIGNOFF: "After the Lead, just before your sign-off",
}
# Which point comes before each stage of the core flow.
_BEFORE = {S.IN_QA: AFTER_WORK, S.IN_LEAD_REVIEW: AFTER_QA, S.AWAITING_SIGNOFF: BEFORE_SIGNOFF}
MAX_STEPS = 8
_MAX_TEXT = 300
FLOW = "The flow"  # who a move made by the flow is recorded as from


def steps_of(team: Team) -> list[dict[str, str]]:
    return [dict(step) for step in team.flow or []]


def describe(session: Session, team: Team) -> dict[str, Any]:
    """The team's whole flow, as the office draws it."""
    roles = {
        member.role_id for member in session.exec(select(Agent).where(Agent.team_id == team.id))
    }
    on_team = {pk(role): role.name for role in session.exec(select(Role)) if pk(role) in roles}
    steps = []
    for step in steps_of(team):
        steps.append({**step, "staffed": step["role"] in on_team.values()})
    return {"team": team.name, "points": POINTS, "steps": steps}


def set_steps(session: Session, team_id: int, steps: list[dict[str, Any]]) -> Team:
    """Replace a team's extra steps. Each has a role, a point, and what it does."""
    team = session.get(Team, team_id)
    if team is None:
        raise BoardError(f"Team {team_id} does not exist")
    if len(steps) > MAX_STEPS:
        raise BoardError(f"A flow has at most {MAX_STEPS} extra steps.")
    roles = {role.name.lower(): role.name for role in session.exec(select(Role))}
    clean: list[dict[str, str]] = []
    taken: set[str] = set()
    for raw in steps:
        role = roles.get(str(raw.get("role", "")).strip().lower())
        if role is None:
            raise BoardError(f"There is no role called {raw.get('role')!r}.")
        point = str(raw.get("at", ""))
        if point not in POINTS:
            raise BoardError(f"A step goes at one of: {', '.join(POINTS)}.")
        does = " ".join(str(raw.get("does", "")).split())[:_MAX_TEXT]
        if not does:
            raise BoardError(f"Say what the {role} does in this step.")
        step_id = _slug(str(raw.get("id") or f"{point}-{role}"), taken)
        clean.append({"id": step_id, "role": role, "at": point, "does": does})
    # Kept in flow order: by point, then as given.
    order = list(POINTS)
    team.flow = sorted(clean, key=lambda step: order.index(step["at"]))
    session.add(team)
    return team


def advance(
    session: Session, task: Task, wanted: TaskStatus, *, actor: str, detail: str
) -> TaskStatus:
    """Move a task on to ``wanted``, unless a step of its team's flow comes first.
    Returns where the task now is."""
    board = Board(session)
    step = _next_step(session, task, wanted)
    if step is None:
        board.transition(pk(task), wanted, actor=actor, detail=detail)
        return wanted
    doer = _doer(session, task, step["role"])
    if doer is None:
        # Nobody on the team does this kind of step: said once, and the flow goes on.
        board.log(task, FLOW, "flow", f"Step skipped: nobody on the team is a {step['role']}")
        task.steps_done = [*task.steps_done, step["id"]]
        session.add(task)
        return advance(session, task, wanted, actor=actor, detail=detail)
    task.step_target = wanted.value
    session.add(task)
    board.transition(pk(task), S.IN_STEP, actor=actor, detail=f"{step['role']}: {step['does']}")
    part = board.create_task(
        team_id=task.team_id,
        title=f"{step['role']} for #{task.id}: {task.title}"[:120],
        created_by=FLOW,
        description=(
            f"Your part in this team's flow, on task #{task.id} ({task.title}):\n"
            f"{step['does']}\n\n"
            "The work so far is already on this branch. Build on it, and change only what "
            "your part needs. If nothing needs changing, say so and change nothing."
        ),
    )
    part.step_of, part.step, part.branch, part.pr_url = (
        pk(task),
        step["id"],
        task.branch,
        task.pr_url,
    )
    part.urgent = task.urgent
    session.add(part)
    board.assign(pk(part), pk(doer), actor=FLOW)
    board.transition(pk(part), S.READY, actor=FLOW)
    return S.IN_STEP


def part_finished(session: Session, part: Task, *, done: bool) -> tuple[Task, TaskStatus] | None:
    """A step is over (``done``, or dropped): the work it belongs to carries on.
    Returns the work and where it now is."""
    if part.step_of is None:
        return None
    task = Board(session).get_task(part.step_of)
    if task.status is not S.IN_STEP:
        return None  # dropped, or sent back while the step was going on
    task.steps_done = [*task.steps_done, part.step]
    session.add(task)
    target = S(task.step_target)
    words = "done" if done else "dropped"
    Board(session).log(task, FLOW, "flow", f"Step {words}: {part.title}")
    return task, advance(session, task, target, actor=FLOW, detail=f"Flow step {words}")


def start_over(task: Task) -> None:
    """The work was sent back: its steps are done again next time round."""
    task.steps_done, task.step_target = [], ""


def is_part(task: Task) -> bool:
    return task.step_of is not None


def _next_step(session: Session, task: Task, wanted: TaskStatus) -> dict[str, str] | None:
    point = _BEFORE.get(wanted)
    if point is None or task.step_of is not None:
        return None
    team = session.get_one(Team, task.team_id)
    return next(
        (s for s in steps_of(team) if s["at"] == point and s["id"] not in task.steps_done), None
    )


def _doer(session: Session, task: Task, role_name: str) -> Agent | None:
    """Someone on the team with the role, other than whoever did the work if possible."""
    query = (
        select(Agent)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .where(Agent.team_id == task.team_id, Role.name == role_name)
        .order_by(col(Agent.id))
    )
    found = list(session.exec(query))
    others = [agent for agent in found if agent.id != task.assignee_id]
    chosen = others or found
    return chosen[0] if chosen else None


def _slug(text: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "step"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    taken.add(name)
    return name


def as_text(team: Team) -> str:
    """For the office's saved changes, which keep each value as one line."""
    return json.dumps(steps_of(team))


DOCUMENTER = {
    "name": "Documenter",
    "purpose": "Keep a project's documentation true to what the code does.",
    "instructions": (
        "Read what changed on the branch before writing. Update the README and the docs "
        "that describe what changed, in the project's own style. Never change code."
    ),
    "output_contract": "A short summary: which docs changed and why.",
    "escalation_rules": "the change is unclear, or the docs it needs are outside docs/ and *.md.",
    "allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write"],
    "write_scope": ["docs/*", "*.md"],
    "model": "claude-haiku-5-5",
    "task_budget_usd": 1.0,
    "max_turns": 25,
}
DOCUMENTER_STEP = {
    "role": "Documenter",
    "at": BEFORE_SIGNOFF,
    "does": "Bring the README and docs up to date with what this change does. Change no code.",
}
