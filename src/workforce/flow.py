"""How a task travels through a team: an ordered list the owner writes, kept by code.

A task's path is a list of steps, done in order:

    The work  ->  QA  ->  The Lead  ->  You sign off

Four steps are always there. The work comes first and your sign-off last; QA and the
Lead can be moved, switched off, or given a condition. Between them a team adds its own:

    do     someone with a role does a part on the same branch, e.g. a Documenter
    check  someone with a role checks the work and passes it or sends it back

Any step but the work and sign-off can have a condition picked from a menu (only if files
in a folder changed, only for error reports, ...). A step can run alongside the one above
it. A check, QA or the Lead can say where failed work goes: back to the work, back to an
earlier step, or stop and ask.

Each workspace has a default path; a team follows it or has its own. A task keeps the path
it started on, so changing a path changes only new work. Nothing here costs a token.
"""

import fnmatch
import json
import re
import threading
import uuid
from collections.abc import Callable
from typing import Any

from sqlmodel import Session, col, select

from workforce.board.service import Board, BoardError
from workforce.models import Agent, Role, Setting, Task, TaskStatus, Team, pk

S = TaskStatus

WORK, QA, LEAD, SIGNOFF = "work", "qa", "lead", "signoff"
DO, CHECK = "do", "check"
CORE = {
    WORK: "The work",
    QA: "QA checks and reviews it",
    LEAD: "The Lead approves it",
    SIGNOFF: "You sign off and merge",
}
KINDS = {DO: "Does a part", CHECK: "Checks it"}
_STAGE = {QA: S.IN_QA, LEAD: S.IN_LEAD_REVIEW, SIGNOFF: S.AWAITING_SIGNOFF}

CONDITIONS = {
    "always": "Always",
    "files": "Only if files in a folder changed",
    "no_files": "Only if no files in a folder changed",
    "docs": "Only if docs changed",
    "code": "Only if more than docs changed",
    "few": "Only if at most this many files changed",
    "many": "Only if more than this many files changed",
    "urgent": "Only for error reports",
    "title": "Only if the title mentions",
}
_NEEDS_VALUE = {"files", "no_files", "few", "many", "title"}
_NEEDS_FILES = {"files", "no_files", "docs", "code", "few", "many"}
ASK = "ask"  # where failed work goes: stop and ask up the chain of command
# QA switched off, or its condition not met: the project's own checks (lint, types,
# tests) still run, by code, with no reviewer. Marked on the task while it is in QA.
CHECKS_ONLY = "checks_only"
MAX_STEPS = 12  # the team's own steps, besides the four always there
_MAX_TEXT = 300
FLOW = "The flow"  # who a move made by the flow is recorded as from

# The files the work changed; the callable returns None if they cannot be found.
Files = Callable[[], list[str] | None] | None

# Steps that run at the same time finish on different threads. Whoever records one as
# over holds this until the record is saved, so two never overwrite each other's.
JOIN = threading.Lock()


def _core(kind: str) -> dict[str, Any]:
    row: dict[str, Any] = {"id": kind, "kind": kind, "role": "", "does": CORE[kind]}
    row.update({"when": {"if": "always", "value": ""}, "with_above": False, "on": True})
    if kind in (QA, LEAD):
        row["on_fail"] = WORK
    return row


DEFAULT_PATH = [_core(WORK), _core(QA), _core(LEAD), _core(SIGNOFF)]


# ------------------------------------------------------------------------ which path


def _setting_key(workspace_id: int | None) -> str:
    return f"flow:{workspace_id if workspace_id is not None else 'main'}"


def workspace_path(session: Session, workspace_id: int | None) -> list[dict[str, Any]]:
    """The path a workspace's teams follow unless they have their own."""
    row = session.get(Setting, _setting_key(workspace_id))
    if row is not None:
        try:
            return upgrade(json.loads(row.value))
        except ValueError:
            pass
    return [dict(step) for step in DEFAULT_PATH]


def own_path(team: Team) -> list[dict[str, Any]] | None:
    """The team's own path, or None if it follows its workspace's."""
    return upgrade(team.flow) if team.flow else None


def team_path(session: Session, team: Team) -> list[dict[str, Any]]:
    return own_path(team) or workspace_path(session, team.person_id)


def path_of(session: Session, task: Task) -> list[dict[str, Any]]:
    """The path a task travels: the one it started on, if it has started."""
    if task.path:
        return upgrade(task.path)
    return team_path(session, session.get_one(Team, task.team_id))


def upgrade(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Paths written before the list editor were extra steps at three points: put the
    four steps that are always there around them. New paths are returned as they are."""
    if not rows or not any("at" in row for row in rows):
        return [dict(row) for row in rows] or [dict(step) for step in DEFAULT_PATH]
    at = {"after_work": [], "after_qa": [], "before_signoff": []}  # type: dict[str, list[Any]]
    renamed = legacy_ids(rows)
    for row in rows:
        at.setdefault(str(row.get("at")), []).append(
            {
                "id": renamed.get(_raw_id(row), _raw_id(row)),
                "kind": DO,
                "role": row.get("role", ""),
                "does": row.get("does", ""),
                "when": {"if": "always", "value": ""},
                "with_above": False,
                "on": True,
            }
        )
    return [
        _core(WORK),
        *at["after_work"],
        _core(QA),
        *at["after_qa"],
        _core(LEAD),
        *at["before_signoff"],
        _core(SIGNOFF),
    ]


def _raw_id(row: dict[str, Any]) -> str:
    return str(row.get("id") or _slug(str(row.get("role", "step")), set()))


def legacy_ids(rows: list[dict[str, Any]]) -> dict[str, str]:
    """An extra step saved before the list editor could be called "qa" or "lead". It is
    renamed apart from the steps always there, so finishing it never counts as QA done,
    and apart from every other step of the same path, so no two become one."""
    if not rows or not any("at" in row for row in rows):
        return {}
    raw = [_raw_id(row) for row in rows]
    taken = set(CORE) | {step for step in raw if step not in CORE}
    renamed: dict[str, str] = {}
    for step in raw:
        if step in CORE and step not in renamed:
            new, number = f"{step}-step", 2
            while new in taken:
                new, number = f"{step}-step-{number}", number + 1
            taken.add(new)
            renamed[step] = new
    return renamed


def _legacy_names(session: Session, team_id: int) -> dict[str, str]:
    team = session.get(Team, team_id)
    return legacy_ids(team.flow or []) if team is not None else {}


# ------------------------------------------------------------------------ changing it


def clean_path(session: Session, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check a path written in the office and return it tidied. Raises ``BoardError``
    saying what is wrong, in words the owner can act on."""
    roles = {role.name.lower(): role.name for role in session.exec(select(Role))}
    kinds = [str(row.get("kind", "")) for row in rows]
    for kind in CORE:
        if kinds.count(kind) != 1:
            raise BoardError(f"A path has exactly one {CORE[kind]!r} step.")
    if kinds[0] != WORK:
        raise BoardError("The work is always the first step.")
    if kinds[-1] != SIGNOFF:
        raise BoardError("Your sign-off is always the last step.")
    if len(rows) - len(CORE) > MAX_STEPS:
        raise BoardError(f"A path has at most {MAX_STEPS} steps of the team's own.")
    clean: list[dict[str, Any]] = []
    taken: set[str] = set(CORE)
    for raw in rows:
        kind = str(raw["kind"])
        if kind in CORE:
            row = _core(kind)
            if kind in (QA, LEAD):
                row["on"] = bool(raw.get("on", True))
        elif kind in KINDS:
            role = roles.get(str(raw.get("role", "")).strip().lower())
            if role is None:
                raise BoardError(f"There is no role called {raw.get('role')!r}.")
            does = " ".join(str(raw.get("does", "")).split())[:_MAX_TEXT]
            if not does:
                raise BoardError(f"Say what the {role} does in this step.")
            wanted = str(raw.get("id") or f"{kind}-{role}")
            row = {"id": _slug(wanted, taken), "kind": kind, "role": role, "does": does}
            row.update({"on": True, "with_above": bool(raw.get("with_above"))})
            # Only checks run at the same time: they read the branch and change nothing.
            # Two parts writing to one branch at once would trip over each other, and a
            # check beside a part would judge a change that is still being made.
            if row["with_above"] and (kind != CHECK or not clean or clean[-1]["kind"] != CHECK):
                raise BoardError(
                    f"Only checks can run at the same time, and only beside another check: "
                    f"the {role} step cannot."
                )
        else:
            raise BoardError(f"A step is one of: {', '.join([*CORE, *KINDS])}.")
        if kind not in (WORK, SIGNOFF):
            row["when"] = _clean_when(raw.get("when"))
        if kind in (QA, LEAD, CHECK):
            row["on_fail"] = str(raw.get("on_fail") or WORK)
        clean.append(row)
    for index, row in enumerate(clean):
        target = row.get("on_fail")
        if target is None or target in (WORK, ASK):
            continue
        earlier = {step["id"]: step for step in clean[:index]}
        if target not in earlier or earlier[target]["kind"] != DO:
            raise BoardError(
                f"Failed work can go back to the work, to an earlier step that does a part, "
                f"or to you: {target!r} is none of those."
            )
    return clean


def _clean_when(raw: Any) -> dict[str, str]:
    when = raw if isinstance(raw, dict) else {}
    test = str(when.get("if") or "always")
    if test not in CONDITIONS:
        raise BoardError(f"A condition is one of: {', '.join(CONDITIONS)}.")
    value = " ".join(str(when.get("value", "")).split())[:100]
    if test in _NEEDS_VALUE and not value:
        raise BoardError(f"{CONDITIONS[test]}: say which.")
    if test in ("few", "many") and not (value.isdigit() and 0 < int(value) <= 1000):
        raise BoardError("The number of files is a whole number from 1 to 1000.")
    return {"if": test, "value": value if test in _NEEDS_VALUE else ""}


def set_team_path(session: Session, team_id: int, rows: list[dict[str, Any]] | None) -> Team:
    """Give a team its own path, or (None) let it follow its workspace's again."""
    team = session.get(Team, team_id)
    if team is None:
        raise BoardError(f"Team {team_id} does not exist")
    team.flow = clean_path(session, rows) if rows is not None else []
    session.add(team)
    return team


def set_workspace_path(
    session: Session, workspace_id: int | None, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    clean = clean_path(session, rows)
    session.merge(Setting(key=_setting_key(workspace_id), value=json.dumps(clean)))
    return clean


def describe(session: Session, team: Team) -> dict[str, Any]:
    """A team's path, as the office draws it, with who on the team does each step."""
    roles = {
        pk(role): role.name
        for role in session.exec(
            select(Role)
            .join(Agent, col(Agent.role_id) == col(Role.id))
            .where(Agent.team_id == team.id)
        )
    }
    path = team_path(session, team)
    return {
        "team": team.name,
        "id": team.id,
        "own": own_path(team) is not None,
        "on_team": sorted(set(roles.values())),
        "path": [
            {**row, "staffed": row["kind"] not in KINDS or row["role"] in roles.values()}
            for row in path
        ],
    }


def as_text(path: list[dict[str, Any]]) -> str:
    """A path in words, for chat."""
    lines = []
    number = 0
    for row in path:
        if not row.get("on", True):
            continue
        if not row.get("with_above"):
            number += 1
        who = f"{row['role']}: " if row["kind"] in KINDS else ""
        when = row.get("when") or {}
        extra = ""
        if when.get("if", "always") != "always":
            value = f" {when['value']}" if when.get("value") else ""
            extra = f" ({CONDITIONS[when['if']].lower()}{value})"
        fail = row.get("on_fail")
        if fail:
            extra += " - if it fails: " + {WORK: "back to the work", ASK: "stop and ask"}.get(
                fail, f"back to {fail}"
            )
        lead = "   and at the same time: " if row.get("with_above") else f"{number}. "
        lines.append(f"{lead}{who}{row['does']}{extra}")
    return "\n".join(lines)


# ------------------------------------------------------------------------ travelling


def go_on(
    session: Session, task: Task, *, actor: str, detail: str, files: Files = None
) -> TaskStatus:
    """Move a task on to the next step of its path. Returns where it now is."""
    if not task.path:
        _start(session, task)
    path = path_of(session, task)
    done = set(task.steps_done or [])
    board = Board(session)
    changed: list[str] | None = None

    def met(row: dict[str, Any]) -> bool:
        nonlocal changed
        when = row.get("when") or {}
        test = when.get("if", "always")
        if test in _NEEDS_FILES:
            if files is None:
                return True  # nothing to tell by: the step is done rather than missed
            if changed is None:
                changed = files()
            if changed is None:
                return True
        return _holds(task, test, str(when.get("value", "")), changed or [])

    index = 0
    while index < len(path):
        row = path[index]
        index += 1
        if row["id"] in done or row["kind"] == WORK:
            continue
        if row["kind"] in _STAGE:
            skipped = row["kind"] != SIGNOFF and (not row.get("on", True) or not met(row))
            if skipped and row["kind"] == QA:
                # No reviewer, but the project's checks are never skipped with QA.
                done.add(row["id"])
                task.steps_done = [step["id"] for step in path if step["id"] in done]
                task.step_target = CHECKS_ONLY
                session.add(task)
                board.transition(pk(task), S.IN_QA, actor=actor, detail=f"{detail}; checks only")
                return S.IN_QA
            if skipped:
                done.add(row["id"])
                continue
            done.add(row["id"])
            task.steps_done = [step["id"] for step in path if step["id"] in done]
            session.add(task)
            board.transition(pk(task), _STAGE[row["kind"]], actor=actor, detail=detail)
            return _STAGE[row["kind"]]
        # A step of the team's own, and any that run alongside it.
        group = [row]
        while index < len(path) and path[index].get("with_above"):
            group.append(path[index])
            index += 1
        running = []
        for step in group:
            if step["id"] in done:
                continue
            if not met(step):
                done.add(step["id"])
                continue
            doer = _doer(session, task, step["role"])
            if doer is None:
                board.log(
                    task, FLOW, "flow", f"Step skipped: nobody on the team is a {step['role']}"
                )
                done.add(step["id"])
                continue
            running.append((step, doer))
        if not running:
            continue
        task.steps_done = [step["id"] for step in path if step["id"] in done]
        slots: list[dict[str, Any]] = [
            {"step": step["id"], "agent": pk(doer), "part": None, "key": uuid.uuid4().hex}
            for step, doer in running
        ]
        task.steps_running = [dict(slot) for slot in slots]
        session.add(task)
        words = "; ".join(f"{step['role']}: {step['does']}" for step, _ in running)
        board.transition(pk(task), S.IN_STEP, actor=actor, detail=words[:500])
        for slot, (step, doer) in zip(slots, running, strict=True):
            if step["kind"] == DO:
                slot["part"] = pk(_make_part(session, task, step, doer))
        # A new list of new rows: changing the saved one in place would not be noticed.
        task.steps_running = [dict(slot) for slot in slots]
        session.add(task)
        return S.IN_STEP
    raise BoardError(f"Task {task.id} has nowhere left to go on its path")  # pragma: no cover


def _start(session: Session, task: Task) -> None:
    """The task's path is fixed when it first moves along it. A task that was already on
    its way before paths were kept has the steps it is past marked done."""
    path = team_path(session, session.get_one(Team, task.team_id))
    task.path = path
    renamed = _legacy_names(session, task.team_id)
    task.steps_done = [renamed.get(step, step) for step in task.steps_done or []]
    stage = task.status
    if stage is S.IN_STEP and task.step_target:
        stage = S(task.step_target)
    if stage not in _STAGE.values():
        return
    kind = next(kind for kind, status in _STAGE.items() if status is stage)
    done = list(task.steps_done or [])
    for row in path:
        if row["kind"] == kind:
            if task.status is not S.IN_STEP:
                done.append(row["id"])
            break
        if row["kind"] in CORE:
            done.append(row["id"])
    task.steps_done = done


def fix_path(session: Session, task: Task) -> None:
    """Fix the path a task travels when work on it starts, so a path changed while it is
    being done applies only to new work. A part never has a path of its own."""
    if not task.path and task.step_of is None:
        _start(session, task)


def runs(session: Session, task: Task, step_id: str, files: Files = None) -> bool:
    """Whether a step that does a part would be done now: its condition holds and someone
    on the team can do it. Failed work is sent back only to a step that will run."""
    row = step_of_path(session, task, step_id)
    if row is None or row["kind"] != DO or _doer(session, task, row["role"]) is None:
        return False
    when = row.get("when") or {}
    test = when.get("if", "always")
    changed: list[str] | None = []
    if test in _NEEDS_FILES:
        changed = files() if files is not None else None
        if changed is None:
            return True
    return _holds(task, test, str(when.get("value", "")), changed or [])


def _holds(task: Task, test: str, value: str, changed: list[str]) -> bool:
    docs = [p for p in changed if p.endswith((".md", ".rst", ".txt")) or p.startswith("docs/")]
    folder = value.strip("/")
    inside = [p for p in changed if p.startswith(folder + "/") or fnmatch.fnmatch(p, value)]
    if test == "files":
        return bool(inside)
    if test == "no_files":
        return not inside
    if test == "docs":
        return bool(docs)
    if test == "code":
        return len(docs) < len(changed)
    if test == "few":
        return len(changed) <= int(value or 0)
    if test == "many":
        return len(changed) > int(value or 0)
    if test == "urgent":
        return task.urgent
    if test == "title":
        return value.lower() in task.title.lower()
    return True


def _make_part(session: Session, task: Task, step: dict[str, Any], doer: Agent) -> Task:
    board = Board(session)
    feedback = next(
        (e.detail for e in reversed(board.events(pk(task))) if e.kind == "feedback"), ""
    )
    again = f"\n\nIt was sent back with this feedback:\n{feedback}" if feedback else ""
    part = board.create_task(
        team_id=task.team_id,
        title=f"{step['role']} for #{task.id}: {task.title}"[:120],
        created_by=FLOW,
        description=(
            f"Your part in this team's flow, on task #{task.id} ({task.title}):\n"
            f"{step['does']}\n\n"
            "The work so far is already on this branch. Build on it, and change only what "
            f"your part needs. If nothing needs changing, say so and change nothing.{again}"
        ),
    )
    part.step_of, part.step = pk(task), step["id"]
    part.branch, part.pr_url = task.branch, task.pr_url
    part.urgent = task.urgent
    session.add(part)
    board.assign(pk(part), pk(doer), actor=FLOW)
    board.transition(pk(part), S.READY, actor=FLOW)
    return part


def checks_waiting(task: Task) -> list[dict[str, Any]]:
    """The checks of the task's path going on now: each {step, agent, key}."""
    if task.status is not S.IN_STEP:
        return []
    return [slot for slot in task.steps_running or [] if slot.get("part") is None]


def step_of_path(session: Session, task: Task, step_id: str) -> dict[str, Any] | None:
    return next((row for row in path_of(session, task) if row["id"] == step_id), None)


def step_over(
    session: Session,
    task: Task,
    step_id: str,
    *,
    done: bool,
    files: Files = None,
    part_id: int | None = None,
    key: str | None = None,
) -> TaskStatus | None:
    """One of the steps going on is over. When none is left, the task goes on.
    Returns where the task now is, or None if it is still waiting or was moved.

    It counts only for the step going on now: a part by its id, a check by its key. A
    late result from before the work was sent back changes nothing. Work started before
    steps were recorded this way has no slots, and its step is taken by name, once."""
    if task.status is not S.IN_STEP:
        return None  # dropped, or sent back while the step was going on
    running = task.steps_running or []
    if running:
        if part_id is not None:
            mine = [slot for slot in running if slot.get("part") == part_id]
        else:
            mine = [slot for slot in running if key is not None and slot.get("key") == key]
        if not mine:
            return None  # from an earlier round of this step
        step_id = str(mine[0]["step"])
    elif step_id in (task.steps_done or []):
        return None
    task.steps_running = [slot for slot in running if slot.get("step") != step_id]
    task.steps_done = [*(task.steps_done or []), step_id]
    session.add(task)
    words = "done" if done else "dropped"
    Board(session).log(task, FLOW, "flow", f"Step {words}: {step_id}")
    if task.steps_running:
        return None
    return go_on(session, task, actor=FLOW, detail=f"Flow step {words}", files=files)


def part_finished(
    session: Session, part: Task, *, done: bool, files: Files = None
) -> tuple[Task, TaskStatus] | None:
    """A part done by someone on the team is over (``done``, or dropped)."""
    if part.step_of is None:
        return None
    task = Board(session).get_task(part.step_of)
    renamed = {} if task.steps_running else _legacy_names(session, task.team_id)
    step = renamed.get(part.step, part.step)
    where = step_over(session, task, step, done=done, files=files, part_id=pk(part))
    return (task, where) if where is not None else None


def finished_parts(session: Session, task: Task) -> list[dict[str, Any]]:
    """Slots whose part is already over but was never recorded as over: a crash between
    the two, say. Found on every round so the work does not wait for ever."""
    if task.status is not S.IN_STEP:
        return []
    over = []
    for slot in task.steps_running or []:
        part = session.get(Task, slot["part"]) if slot.get("part") else None
        if part is not None and part.status in (S.DONE, S.CANCELLED):
            over.append({**slot, "done": part.status is S.DONE})
    return over


def where_failed_work_goes(session: Session, task: Task, step_id: str) -> str:
    """For QA, the Lead or a check: back to the work, to an earlier step, or ask."""
    row = step_of_path(session, task, step_id)
    return str((row or {}).get("on_fail") or WORK)


def back_to(session: Session, task: Task, target: str) -> None:
    """Failed work goes back to an earlier step that does a part: everything from that
    step on is done again. Parts still going on are dropped."""
    drop_running(session, task)
    path = path_of(session, task)
    ids = [row["id"] for row in path]
    task.steps_done = ids[: ids.index(target)] if target in ids else [WORK]
    session.add(task)


def start_over(task: Task) -> None:
    """The work was sent back to its author: every step is done again next time round."""
    task.steps_done, task.step_target, task.steps_running = [], "", []


def drop_running(session: Session, task: Task) -> None:
    board = Board(session)
    for slot in task.steps_running or []:
        if slot.get("part"):
            part = session.get(Task, slot["part"])
            if part is not None and part.status not in (S.DONE, S.CANCELLED, S.IN_PROGRESS):
                board.transition(pk(part), S.CANCELLED, actor=FLOW, detail="The work was sent back")
    task.steps_running = []


def give_keys(task: Task) -> None:
    """Checks saved before each had a key get one each now, so they can finish."""
    slots = task.steps_running or []
    if any(not slot.get("part") and not slot.get("key") for slot in slots):
        task.steps_running = [
            {**slot, "key": slot.get("key") or uuid.uuid4().hex}
            if not slot.get("part")
            else dict(slot)
            for slot in slots
        ]


def checks_only(task: Task) -> bool:
    return task.status is S.IN_QA and task.step_target == CHECKS_ONLY


def is_part(task: Task) -> bool:
    return task.step_of is not None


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
    "kind": DO,
    "role": "Documenter",
    "does": "Bring the README and docs up to date with what this change does. Change no code.",
    "when": {"if": "code", "value": ""},
    "with_above": False,
}


def with_documenter(path: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tutorial: a Documenter step just before your sign-off, if there is none."""
    if any(row.get("role") == "Documenter" for row in path):
        return path
    return [*path[:-1], dict(DOCUMENTER_STEP), path[-1]]
