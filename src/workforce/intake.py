"""How a request comes in: who receives it, and what happens before work starts.

Your requests go to the Captain, who splits them between teams, unless the workspace sends
them straight to one team. At a team, a request (a brief) travels an ordered list:

    It reaches the team  ->  [someone looks at it first]  ->  The Lead plans tasks
                         ->  [you approve the plan]       ->  The tasks are handed out

Steps in brackets are optional. Anyone with a role (the Architect, a Researcher) can look
at a request before the Lead plans it; what they say goes to the Lead with the request.
The plan can be capped at a number of tasks, and can wait for your approval before any
work starts. Tasks go to whom the Lead picks, or to whoever is least busy.

Each workspace has a default; a team follows it or has its own, as with ``flow``.
"""

import json
import re
from typing import Any

from sqlmodel import Session, col, select

from workforce.board.service import BoardError
from workforce.models import Agent, AgentKind, Brief, Role, Setting, Team
from workforce.people import id_or_none, owner_of

ARRIVES, ADVISE, PLAN, APPROVE, ASSIGN = "arrives", "advise", "plan", "approve", "assign"
CORE = {
    ARRIVES: "The request reaches the team",
    PLAN: "The Lead plans it into tasks",
    APPROVE: "You approve the plan before work starts",
    ASSIGN: "The tasks are handed out",
}
KINDS = {ADVISE: "Looks at it before the Lead plans"}
CAPTAIN = "captain"
CONDITIONS = {
    "always": "Always",
    "urgent": "Only for error reports",
    "mentions": "Only if the request mentions",
    "long": "Only if the request is longer than this many words",
    "many_tasks": "Only if the plan has more than this many tasks",
}
_NEEDS_VALUE = {"mentions", "long", "many_tasks"}
_NUMBERS = {"long", "many_tasks"}
ASSIGN_HOW = {
    "lead": "To whom the Lead picks, if they may change the files",
    "least_busy": "To whoever is least busy and may change the files",
}
MAX_ADVISERS = 4
_MAX_TEXT = 300


def _core(kind: str) -> dict[str, Any]:
    row: dict[str, Any] = {"id": kind, "kind": kind, "role": "", "does": CORE[kind]}
    if kind == PLAN:
        row["max_tasks"] = 0  # 0: as many as it takes
    if kind == APPROVE:
        row.update({"on": False, "when": {"if": "always", "value": ""}})
    if kind == ASSIGN:
        row["how"] = "lead"
    return row


DEFAULT_PATH = [_core(ARRIVES), _core(PLAN), _core(APPROVE), _core(ASSIGN)]


# ------------------------------------------------------------------------ reading


def _key(workspace_id: int | None) -> str:
    return f"intake:{workspace_id if workspace_id is not None else 'main'}"


def _stored(session: Session, workspace_id: int | None) -> dict[str, Any]:
    row = session.get(Setting, _key(workspace_id))
    if row is None:
        return {}
    try:
        found: dict[str, Any] = json.loads(row.value)
    except ValueError:
        return {}
    return found


def receiver(session: Session, workspace_id: int | None) -> str | int:
    """Who a workspace's requests go to: the Captain, or one team's id."""
    found = _stored(session, workspace_id).get("receiver", CAPTAIN)
    if found == CAPTAIN:
        return CAPTAIN
    team = session.get(Team, int(found))
    if team is None or team.retired or team.person_id != workspace_id:
        return CAPTAIN  # the team went: back to the Captain
    return int(found)


def workspace_path(session: Session, workspace_id: int | None) -> list[dict[str, Any]]:
    rows = _stored(session, workspace_id).get("path")
    return [dict(row) for row in rows] if rows else [dict(row) for row in DEFAULT_PATH]


def own_path(team: Team) -> list[dict[str, Any]] | None:
    return [dict(row) for row in team.intake] if team.intake else None


def team_path(session: Session, team: Team) -> list[dict[str, Any]]:
    return own_path(team) or workspace_path(session, team.person_id)


def row(path: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    return next(step for step in path if step["kind"] == kind)


def advisers(path: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [step for step in path if step["kind"] == ADVISE]


def holds(step: dict[str, Any], brief: Brief, tasks: int = 0) -> bool:
    """Whether a step's condition holds for this request (and plan, when there is one)."""
    when = step.get("when") or {}
    test, value = when.get("if", "always"), str(when.get("value", ""))
    if test == "urgent":
        return brief.urgent
    if test == "mentions":
        return value.lower() in brief.text.lower()
    if test == "long":
        return len(brief.text.split()) > int(value or 0)
    if test == "many_tasks":
        return tasks > int(value or 0)
    return True


def wants_approval(path: list[dict[str, Any]], brief: Brief, tasks: int) -> bool:
    step = row(path, APPROVE)
    return bool(step.get("on")) and holds(step, brief, tasks)


def adviser_for(session: Session, team: Team, role_name: str) -> Agent | None:
    """Someone with the role in the team's own workspace: on the team if possible. The
    company-wide agents (the Architect, the Archivist, the Coach) serve every workspace,
    paid for by the one that asks; nobody else is borrowed from another workspace."""
    shared = (AgentKind.ARCHITECT, AgentKind.ARCHIVIST, AgentKind.COACH)
    found = [
        agent
        for agent in session.exec(
            select(Agent)
            .join(Role, col(Role.id) == col(Agent.role_id))
            .where(Role.name == role_name)
            .order_by(col(Agent.id))
        )
        if agent.kind in shared or id_or_none(owner_of(session, agent)) == team.person_id
    ]
    on_team = [agent for agent in found if agent.team_id == team.id]
    chosen = on_team or found
    return chosen[0] if chosen else None


# ------------------------------------------------------------------------ changing


def clean_path(session: Session, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    roles = {role.name.lower(): role.name for role in session.exec(select(Role))}
    kinds = [str(step.get("kind", "")) for step in rows]
    for kind in CORE:
        if kinds.count(kind) != 1:
            raise BoardError(f"A request's path has exactly one {CORE[kind]!r} step.")
    if kinds[0] != ARRIVES or kinds[-1] != ASSIGN:
        raise BoardError("The request reaching the team is first; handing out tasks is last.")
    if kinds.index(APPROVE) < kinds.index(PLAN):
        raise BoardError("You can only approve the plan after the Lead has made it.")
    if any(kind == ADVISE and index > kinds.index(PLAN) for index, kind in enumerate(kinds)):
        raise BoardError("Someone can look at the request only before the Lead plans it.")
    if kinds.count(ADVISE) > MAX_ADVISERS:
        raise BoardError(f"At most {MAX_ADVISERS} people look at a request before the Lead.")
    clean: list[dict[str, Any]] = []
    taken: set[str] = set(CORE)
    for raw in rows:
        kind = str(raw["kind"])
        if kind == ADVISE:
            role = roles.get(str(raw.get("role", "")).strip().lower())
            if role is None:
                raise BoardError(f"There is no role called {raw.get('role')!r}.")
            does = " ".join(str(raw.get("does", "")).split())[:_MAX_TEXT]
            if not does:
                raise BoardError(f"Say what the {role} looks at.")
            step: dict[str, Any] = {"id": _slug(str(raw.get("id") or role), taken), "kind": ADVISE}
            step.update({"role": role, "does": does, "when": _clean_when(raw.get("when"), kind)})
        elif kind in CORE:
            step = _core(kind)
            if kind == PLAN:
                most = raw.get("max_tasks") or 0
                if not str(most).isdigit() or int(most) > 20:
                    raise BoardError("The most tasks in a plan is a number from 0 (any) to 20.")
                step["max_tasks"] = int(most)
            elif kind == APPROVE:
                step["on"] = bool(raw.get("on"))
                step["when"] = _clean_when(raw.get("when"), kind)
            elif kind == ASSIGN:
                how = str(raw.get("how") or "lead")
                if how not in ASSIGN_HOW:
                    raise BoardError(
                        f"Tasks are handed out one of these ways: {', '.join(ASSIGN_HOW)}."
                    )
                step["how"] = how
        else:
            raise BoardError(f"A step is one of: {', '.join([*CORE, *KINDS])}.")
        clean.append(step)
    return clean


def _clean_when(raw: Any, kind: str) -> dict[str, str]:
    when = raw if isinstance(raw, dict) else {}
    test = str(when.get("if") or "always")
    if test not in CONDITIONS or (test == "many_tasks" and kind != APPROVE):
        raise BoardError(f"That condition does not fit this step: {test!r}.")
    value = " ".join(str(when.get("value", "")).split())[:100]
    if test in _NEEDS_VALUE and not value:
        raise BoardError(f"{CONDITIONS[test]}: say which.")
    if test in _NUMBERS and not (value.isdigit() and 0 < int(value) <= 10000):
        raise BoardError(f"{CONDITIONS[test]}: a whole number.")
    return {"if": test, "value": value if test in _NEEDS_VALUE else ""}


def set_workspace(
    session: Session,
    workspace_id: int | None,
    *,
    path: list[dict[str, Any]] | None = None,
    to: str | int | None = None,
) -> dict[str, Any]:
    """Change a workspace's default path, or who its requests go to (Captain or a team)."""
    stored = _stored(session, workspace_id)
    if path is not None:
        stored["path"] = clean_path(session, path)
    if to is not None:
        if to != CAPTAIN:
            team = session.get(Team, int(to))
            if team is None or team.retired or team.person_id != workspace_id:
                raise BoardError("Requests can go straight only to a team of this workspace.")
            to = int(to)
        stored["receiver"] = to
    session.merge(Setting(key=_key(workspace_id), value=json.dumps(stored)))
    return stored


def set_team_path(session: Session, team_id: int, rows: list[dict[str, Any]] | None) -> Team:
    team = session.get(Team, team_id)
    if team is None:
        raise BoardError(f"Team {team_id} does not exist")
    team.intake = clean_path(session, rows) if rows is not None else []
    session.add(team)
    return team


def describe(session: Session, team: Team) -> dict[str, Any]:
    return {"team": team.name, "id": team.id, "own": own_path(team) is not None,
            "path": team_path(session, team)}  # fmt: skip


def notes_for_lead(brief: Brief) -> str:
    """What the people who looked at the request said, put in front of the Lead."""
    said = [f"- {note['role']}: {note['text']}" for note in brief.notes or [] if note.get("text")]
    return "Before you plan, these looked at the request:\n" + "\n".join(said) if said else ""


def _slug(text: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "step"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    taken.add(name)
    return name
