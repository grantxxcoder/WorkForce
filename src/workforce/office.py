"""What the office view shows: every room, who is in it, and what they are doing."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, func, select

from workforce import looks, stop, workspaces
from workforce import people as persons
from workforce.board.service import Board, BoardError, NotFoundError
from workforce.inbox import waiting
from workforce.labels import NAMED, format_label, shown_name
from workforce.models import (
    Activity,
    Agent,
    AgentKind,
    CoachDrill,
    Directive,
    DrillResult,
    Incident,
    IncidentStatus,
    Project,
    Retraining,
    RetrainingStatus,
    Role,
    Setting,
    Task,
    TaskStatus,
    Team,
    Transcript,
    pk,
)
from workforce.teams import active_teams

TRAINING_ROOM = "training"
# Looks for the whole office. "default" lets each team pick its own room theme.
DEFAULT_MODE = "default"
MODES = {DEFAULT_MODE: "Default", "smart-operator": "Smart Operator AI"}
_MODE_KEY = "office_mode"
_DRILL_JOBS = ("retrain:", "fitness:")  # jobs that send an agent to the Training Room
_TRAINING_COLUMNS = (
    ("incident", "Incidents"),
    ("due", "Drill due"),
    ("coaching", "With Coach"),
    ("passed", "Passed"),
    ("failed", "Failed"),
)
THEMES = ("midnight-neon", "nordic-wood", "retro-terminal", "sunset-studio")
_UNFINISHED = [
    TaskStatus.IN_PROGRESS,
    TaskStatus.BLOCKED,
    TaskStatus.IN_QA,
    TaskStatus.IN_LEAD_REVIEW,
    TaskStatus.IN_STEP,
    TaskStatus.AWAITING_SIGNOFF,
    TaskStatus.READY,
]
_JOB_PHRASES = {
    "task": "Working on task #{id}",
    "qa": "Reviewing task #{id}",
    "approval": "Giving final approval to task #{id}",
    "brief": "Planning brief #{id}",
    "directive": "Planning request #{id}",
    "question": "Answering question #{id}",
    "chat": "Talking to the owner",
    "incident": "Writing a drill for incident #{id}",
    "standard": "Applying a new standard",
    "coaching": "Correcting a role after a failed drill",
    "retrain": "Taking a training drill",
    "fitness": "Taking the fitness test",
    "team-review": "Deciding who on the team needs retraining",
}
# The wall board folds the nine task states into five columns.
BOARD_COLUMNS: tuple[tuple[str, str, tuple[TaskStatus, ...]], ...] = (
    ("todo", "To do", (TaskStatus.BACKLOG, TaskStatus.READY)),
    ("doing", "Doing", (TaskStatus.IN_PROGRESS,)),
    ("review", "Review", (TaskStatus.IN_QA, TaskStatus.IN_LEAD_REVIEW, TaskStatus.IN_STEP)),
    ("signoff", "Sign-off", (TaskStatus.AWAITING_SIGNOFF,)),
    ("done", "Done", (TaskStatus.DONE,)),
)
_COLUMN_OF = {status: key for key, _, statuses in BOARD_COLUMNS for status in statuses}
_DONE_SHOWN = 5
_LOG_ENTRIES = 8
_EXCERPT_CHARS = 700
_REPLY_FIELDS = ("summary", "question", "report", "answer", "note", "message")


def office_mode(session: Session, workspace_id: int | None = None) -> str:
    """The look of a workspace's office: its own if chosen, else the office's."""
    for key in ([f"{_MODE_KEY}:{workspace_id}"] if workspace_id is not None else []) + [_MODE_KEY]:
        saved = session.get(Setting, key)
        if saved and saved.value in MODES:
            return saved.value
    return DEFAULT_MODE


def set_mode(session: Session, mode: str, workspace_id: int | None = None) -> str:
    """Choose the look of a workspace's office (None: the main one's, and the default)."""
    if mode not in MODES:
        raise BoardError(f"Unknown office theme {mode!r}. Choose one of: {', '.join(MODES)}")
    key = _MODE_KEY if workspace_id is None else f"{_MODE_KEY}:{workspace_id}"
    session.merge(Setting(key=key, value=mode))
    return mode


def set_theme(session: Session, team_id: int, theme: str) -> Team:
    team = session.get(Team, team_id)
    if team is None:
        raise NotFoundError(f"Team {team_id} does not exist")
    if theme not in THEMES:
        raise BoardError(f"Unknown theme {theme!r}. Choose one of: {', '.join(THEMES)}")
    team.theme = theme
    session.add(team)
    return team


def wall_board(session: Session, team_id: int | None = None) -> list[dict[str, Any]]:
    """The cards for a wall board: one team's tasks, or every team's when ``team_id`` is None.

    A blocked task stays in the column where it got stuck. Cancelled tasks are left off,
    and only the most recently finished few are kept under Done.
    """
    board = Board(session)
    query = select(Task).where(col(Task.status) != TaskStatus.CANCELLED).order_by(col(Task.id))
    if team_id is not None:
        query = query.where(Task.team_id == team_id)
    columns: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in BOARD_COLUMNS}
    finished: list[Task] = []
    for task in session.exec(query):
        if task.status is TaskStatus.DONE:
            finished.append(task)
            continue
        blocked = task.status is TaskStatus.BLOCKED
        stage = board.blocked_from(pk(task)) if blocked else task.status
        columns[_COLUMN_OF.get(stage, "todo")].append(_card(task, blocked))
    finished.sort(key=lambda task: task.updated_at, reverse=True)
    columns["done"] = [_card(task, False) for task in finished[:_DONE_SHOWN]]
    return [
        {"key": key, "label": label, "cards": columns[key], "hidden": 0}
        | ({"hidden": max(0, len(finished) - _DONE_SHOWN)} if key == "done" else {})
        for key, label, _ in BOARD_COLUMNS
    ]


BURROW = "burrow"
_BINDER_COLUMNS = [("revisit", "Needs revisit"), ("writing", "Writing"), ("current", "Current")]


def burrow_board() -> list[dict[str, Any]]:
    """The Burrow's wall board: binder sections by how true they still are.

    Empty until the binder exists; its sections will fill these columns.
    """
    return [
        {"key": key, "label": label, "cards": [], "hidden": 0} for key, label in _BINDER_COLUMNS
    ]


def training_board(session: Session) -> list[dict[str, Any]]:
    """The Training Room's wall board: incidents on the left, retraining moving right."""
    drills = {drill.id: drill for drill in session.exec(select(CoachDrill))}
    columns: dict[str, list[dict[str, Any]]] = {key: [] for key, _ in _TRAINING_COLUMNS}
    waiting = select(Incident).where(Incident.status == IncidentStatus.OPEN)
    for incident in session.exec(waiting.order_by(col(Incident.id))):
        title = f"{incident.agent_label}: {incident.detail}"
        columns["incident"].append(_training_card(f"I{incident.id}", title, incident.agent_id))
    for retraining in session.exec(select(Retraining).order_by(col(Retraining.id))):
        card = _training_card(
            f"R{retraining.id}",
            drills[retraining.drill_id].title,
            retraining.agent_id,
            blocked=retraining.status is RetrainingStatus.FAILED,
        )
        columns[retraining.status.value].append(card)
    passed = columns["passed"]
    columns["passed"] = passed[-_DONE_SHOWN:][::-1]
    return [
        {"key": key, "label": label, "cards": columns[key], "hidden": 0}
        | ({"hidden": max(0, len(passed) - _DONE_SHOWN)} if key == "passed" else {})
        for key, label in _TRAINING_COLUMNS
    ]


def _training_card(
    card_id: str, title: str, agent_id: int, *, blocked: bool = False
) -> dict[str, Any]:
    return {
        "id": card_id,
        "title": title[:80],
        "assignee_id": agent_id,
        "status": "training",
        "blocked": blocked,
    }


def _card(task: Task, blocked: bool) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "assignee_id": task.assignee_id,
        "status": task.status.value,
        "blocked": blocked,
    }


def describe_job(about: str) -> str:
    """Turn a job key such as ``qa:3`` into words."""
    kind, _, number = about.partition(":")
    return _JOB_PHRASES.get(kind, about).format(id=number)


def office_state(
    session: Session, *, monthly_cap_usd: float = 100.0, person_id: int | None = None
) -> dict[str, Any]:
    """Everything the office view draws. The header's counts are ``person_id``'s
    workspace's; None is the main one."""
    looking_at = person_id  # kept: ``person_id`` is reused for each person's rooms below
    activity = {row.agent_id: row for row in session.exec(select(Activity))}
    people = list(
        session.exec(
            select(Agent, Role)
            .join(Role, col(Role.id) == col(Agent.role_id))
            .order_by(col(Agent.id))
        )
    )

    project_of = {
        team_id: name
        for team_id, name in session.exec(
            select(Team.id, Project.name).join(Project, col(Project.id) == col(Team.project_id))
        )
    }

    def members(team_id: int | None) -> list[dict[str, Any]]:
        return [
            {
                **_agent_view(session, agent, role, activity.get(agent.id or 0)),
                "project": project_of.get(agent.team_id) if agent.team_id is not None else None,
                "whose": agent.person_id,  # for an agent with no team; None is the host's
            }
            for agent, role in people
            if agent.team_id == team_id
        ]

    rooms: list[dict[str, Any]] = []
    # The Architect works beside the Captain: both answer to the owner alone.
    head_office = (AgentKind.CAPTAIN, AgentKind.ARCHITECT)
    host = persons.host(session)
    folk = persons.owners(session)
    names = {pk(person): person.name for person in folk}
    workspace_ids = {pk(person) for person in folk if person.workspace}
    company = {person.name: persons.company_of(session, person) for person in folk}
    captains = sorted(
        (m for m in members(None) if m["kind"] in head_office and m["whose"] is None),
        key=lambda m: head_office.index(m["kind"]),
    )
    if captains:
        rooms.append(
            {
                "id": "captain",
                "name": "Captain's Office",
                "theme": None,
                "paused": False,
                "agents": captains,
                "board": wall_board(session),  # the Captain sees every team's work
            }
        )
    coaches = [m for m in members(None) if m["kind"] == AgentKind.COACH]
    if coaches:
        rooms.append(
            {
                "id": TRAINING_ROOM,
                "name": "Training Room",
                "theme": None,
                "paused": False,
                "agents": coaches,
                "board": training_board(session),
            }
        )
    for team in active_teams(session):
        rooms.append(
            {
                "id": team.id,
                "name": team.name,
                "type": team.type.value,
                "theme": team.theme,
                "paused": team.paused,
                "agents": members(team.id),
                "board": wall_board(session, team.id),
                "owner": names.get(team.person_id or 0, host.name),
            }
        )
    # Anyone else with agents here has a Captain of their own, in an office of its own.
    for person_id, name in names.items():
        theirs = [m for m in members(None) if m["whose"] == person_id]
        if theirs:
            rooms.append(
                {
                    "id": f"captain-{person_id}",
                    "name": f"Captain's Office ({name})"
                    if person_id in workspace_ids
                    else f"{name}'s Captain",
                    "theme": None,
                    "paused": False,
                    "agents": theirs,
                    "board": wall_board(session),
                    "owner": name,
                }
            )
    # Last, so adding it never moves a room you already know.
    archivists = [m for m in members(None) if m["kind"] == AgentKind.ARCHIVIST]
    if archivists:
        rooms.append(
            {
                "id": BURROW,
                "name": "The Burrow",
                "theme": None,
                "paused": False,
                "agents": archivists,
                "board": burrow_board(),
            }
        )

    by_name = {person.name: person for person in folk}
    for room in rooms:
        room.setdefault("owner", host.name)  # everything else is the host's
        room["company"] = company[room["owner"]]
        owner = by_name.get(room["owner"])
        # Which of the host's workspaces it is in, if it is one: the office switches by it.
        room["workspace"] = pk(owner) if owner is not None and owner.workspace else None
        for member in room["agents"]:
            member["owner"] = room["owner"]
            del member["whose"]
    # The header counts the workspace being looked at: its rooms, its inbox, its spending.
    workspace = workspaces.get(session, looking_at)
    today, month = workspaces.periods()
    mine = [room for room in rooms if room["owner"] == workspace.name]
    latest = session.exec(select(Directive).order_by(col(Directive.id).desc())).first()
    everyone = [agent for room in mine for agent in room["agents"]]
    return {
        "themes": list(THEMES),
        "mode": office_mode(session, looking_at),
        "looks": looks.looks(session, looking_at),  # the workspace's own looks for its roles
        "modes": [{"key": key, "label": label} for key, label in MODES.items()],
        "rooms": rooms,
        "summary": {
            "working": sum(agent["state"] == "working" for agent in everyone),
            "blocked": sum(agent["state"] == "blocked" for agent in everyone),
            # The same list the workspace's inbox shows.
            "waiting_on_owner": len(waiting(session, looking_at)),
            "spent_today_usd": round(workspaces.spent(session, workspace, today), 4),
            "spent_month_usd": round(workspaces.spent(session, workspace, month), 4),
            # Its own cap if set; the main one otherwise has the office's.
            "monthly_cap_usd": workspace.monthly_cap_usd
            or (monthly_cap_usd if workspace.host else 0.0),
            "workspace": workspaces.describe(session, looking_at),
            "workspaces": len(workspaces.everyone(session)),
            "stopped": stop.stopped(session),
        },
        "latest_request": {"id": latest.id, "text": latest.text, "status": latest.status.value}
        if latest
        else None,
    }


def agents_directory(session: Session) -> list[dict[str, Any]]:
    """Everyone in the office with what the Agents view shows on a tile, front and back."""
    roles = {
        agent.id: role
        for agent, role in session.exec(
            select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id))
        )
    }
    week_ago = datetime.now(UTC) - timedelta(days=7)
    spent = dict(
        session.exec(
            select(Transcript.agent_id, func.sum(Transcript.cost_usd))
            .where(Transcript.created_at >= week_ago)
            .group_by(col(Transcript.agent_id))
        ).all()
    )
    last_active = dict(
        session.exec(
            select(Transcript.agent_id, func.max(Transcript.created_at)).group_by(
                col(Transcript.agent_id)
            )
        ).all()
    )
    # An agent's fitness is its latest result on each drill it has taken.
    drills: dict[int, dict[str, bool]] = {}
    for result in session.exec(select(DrillResult).order_by(col(DrillResult.id))):
        drills.setdefault(result.agent_id, {})[result.drill] = result.passed

    directory = []
    for room in office_state(session)["rooms"]:
        for member in room["agents"]:
            role = roles[member["id"]]
            taken = drills.get(member["id"])
            active = last_active.get(member["id"])
            directory.append(
                {
                    **{key: member[key] for key in _TILE_FIELDS},
                    "team": room["name"],
                    "room": room["id"],
                    "tools": list(role.allowed_tools),
                    "write_scope": list(role.write_scope),
                    "internet": role.internet,
                    "spend_week_usd": round(float(spent.get(member["id"]) or 0.0), 4),
                    "fitness": {"passed": sum(taken.values()), "total": len(taken)}
                    if taken
                    else None,
                    "last_active": active.isoformat() if active else None,
                }
            )
    return directory


_TILE_FIELDS = (
    "id", "name", "named", "role", "kind", "project", "owner", "model", "model_own",
    "online", "state", "doing", "task",
)  # fmt: skip


def _agent_view(
    session: Session, agent: Agent, role: Role, active: Activity | None
) -> dict[str, Any]:
    tasks = list(
        session.exec(
            select(Task)
            .where(Task.assignee_id == agent.id, col(Task.status).in_(_UNFINISHED))
            .order_by(col(Task.id))
        )
    )
    tasks.sort(key=lambda task: _UNFINISHED.index(task.status))
    current = tasks[0] if tasks else None
    if active is not None:
        state = "working"
    elif any(task.status is TaskStatus.BLOCKED for task in tasks):
        state = "blocked"
    else:
        state = "idle"
    log = session.exec(
        select(Transcript)
        .where(Transcript.agent_id == agent.id)
        .order_by(col(Transcript.id).desc())
        .limit(_LOG_ENTRIES)
    )
    return {
        "id": agent.id,
        "name": shown_name(agent, role),
        "named": agent.kind in NAMED,  # only the Captain and Leads have a name to show
        "role": role.name,
        "kind": agent.kind.value,
        "label": format_label(agent, role),
        "model": agent.model_under(role),
        "model_own": bool(agent.model),  # chosen for this agent, not inherited from its role
        "online": active is not None,
        "training": active is not None and active.about.startswith(_DRILL_JOBS),
        "state": state,
        "doing": describe_job(active.about) if active else "",
        "open_tasks": len(tasks),
        "since": active.started_at.isoformat() if active else None,
        "task": {"id": current.id, "title": current.title, "status": current.status.value}
        if current
        else None,
        "log": [
            {
                "at": entry.created_at.isoformat(),
                "about": describe_job(entry.about),
                "ok": entry.ok,
                "cost_usd": entry.cost_usd,
                "text": _excerpt(entry.reply),
            }
            for entry in log
        ],
    }


def _excerpt(reply: str) -> str:
    """The readable part of a recorded reply: its main field if structured, else the text."""
    text = reply
    try:
        data = json.loads(reply)
    except ValueError:
        data = None
    if isinstance(data, dict):
        decision = data.get("decision") or data.get("status") or ""
        body = next((str(data[key]) for key in _REPLY_FIELDS if data.get(key)), "")
        items = data.get("tasks") or data.get("assignments") or []
        listed = "; ".join(str(item.get("title") or item.get("team") or "") for item in items)
        text = " - ".join(part for part in (decision, body or listed) if part)
    text = text.strip()
    return text if len(text) <= _EXCERPT_CHARS else text[:_EXCERPT_CHARS] + "..."
