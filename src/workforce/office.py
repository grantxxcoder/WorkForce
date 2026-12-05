"""What the office view shows: every room, who is in it, and what they are doing."""

import json
from datetime import UTC, datetime
from typing import Any

from sqlmodel import Session, col, func, select

from workforce.board.service import BoardError, NotFoundError
from workforce.labels import format_label
from workforce.models import (
    Activity,
    Agent,
    AgentKind,
    Role,
    Task,
    TaskStatus,
    Team,
    Transcript,
)
from workforce.owner import OwnerDesk

THEMES = ("midnight-neon", "nordic-wood", "retro-terminal", "sunset-studio")
_UNFINISHED = [
    TaskStatus.IN_PROGRESS,
    TaskStatus.BLOCKED,
    TaskStatus.IN_QA,
    TaskStatus.IN_LEAD_REVIEW,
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
}
_LOG_ENTRIES = 8
_EXCERPT_CHARS = 700
_REPLY_FIELDS = ("summary", "question", "report", "answer", "note", "message")


def set_theme(session: Session, team_id: int, theme: str) -> Team:
    team = session.get(Team, team_id)
    if team is None:
        raise NotFoundError(f"Team {team_id} does not exist")
    if theme not in THEMES:
        raise BoardError(f"Unknown theme {theme!r}. Choose one of: {', '.join(THEMES)}")
    team.theme = theme
    session.add(team)
    return team


def describe_job(about: str) -> str:
    """Turn a job key such as ``qa:3`` into words."""
    kind, _, number = about.partition(":")
    return _JOB_PHRASES.get(kind, about).format(id=number)


def office_state(session: Session) -> dict[str, Any]:
    activity = {row.agent_id: row for row in session.exec(select(Activity))}
    people = list(
        session.exec(
            select(Agent, Role)
            .join(Role, col(Role.id) == col(Agent.role_id))
            .order_by(col(Agent.id))
        )
    )

    def members(team_id: int | None) -> list[dict[str, Any]]:
        return [
            _agent_view(session, agent, role, activity.get(agent.id or 0))
            for agent, role in people
            if agent.team_id == team_id
        ]

    rooms: list[dict[str, Any]] = []
    captains = [m for m in members(None) if m["kind"] == AgentKind.CAPTAIN]
    if captains:
        rooms.append(
            {
                "id": "captain",
                "name": "Captain's Office",
                "theme": None,
                "paused": False,
                "agents": captains,
            }
        )
    for team in session.exec(select(Team).order_by(col(Team.id))):
        rooms.append(
            {
                "id": team.id,
                "name": team.name,
                "type": team.type.value,
                "theme": team.theme,
                "paused": team.paused,
                "agents": members(team.id),
            }
        )

    inbox = OwnerDesk(session).inbox()
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    spent = session.exec(
        select(func.coalesce(func.sum(Transcript.cost_usd), 0.0)).where(
            Transcript.created_at >= midnight
        )
    ).one()
    everyone = [agent for room in rooms for agent in room["agents"]]
    return {
        "themes": list(THEMES),
        "rooms": rooms,
        "summary": {
            "working": sum(agent["state"] == "working" for agent in everyone),
            "blocked": sum(agent["state"] == "blocked" for agent in everyone),
            "waiting_on_owner": len(inbox.questions)
            + len(inbox.awaiting_signoff)
            + len(inbox.blocked)
            + len(inbox.failed_directives)
            + len(inbox.failed_briefs),
            "spent_today_usd": round(float(spent), 4),
        },
    }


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
        "name": agent.name,
        "role": role.name,
        "kind": agent.kind.value,
        "label": format_label(agent, role),
        "online": active is not None,
        "state": state,
        "doing": describe_job(active.about) if active else "",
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
