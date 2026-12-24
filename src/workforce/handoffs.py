"""Who hands work to whom: which teams the Captain gives requests to, and which roles a
Lead gives tasks to.

Everything else that moves work between people is set where it happens, and only shown
alongside these: the steps of a task's path (``flow``), who looks at a request first
(``intake``) and who a question goes to (``asking``). The Rules of engagement draw the
same lines, so the two views always agree.

A Lead plans by files, and code gives each task to someone allowed to change them (see
``routing``). These lists narrow who that can be: a Documenter kept out of the Lead's
list still does its step of a task's path, but is never given a build task.
"""

import json
from typing import Any

from sqlmodel import Session, select

from workforce.board.service import BoardError
from workforce.models import Role, Setting, Team

ANYONE = "anyone"
EVERY_TEAM = "every"


def _key(workspace_id: int | None) -> str:
    return f"handoffs:{workspace_id if workspace_id is not None else 'main'}"


def _stored(session: Session, workspace_id: int | None) -> dict[str, Any]:
    row = session.get(Setting, _key(workspace_id))
    if row is None:
        return {}
    try:
        found: dict[str, Any] = json.loads(row.value)
    except ValueError:
        return {}
    return found


def workspace_lists(session: Session, workspace_id: int | None) -> dict[str, Any]:
    stored = _stored(session, workspace_id)
    return {
        "captain_briefs": stored.get("captain_briefs", EVERY_TEAM),
        "lead_gives_to": stored.get("lead_gives_to", [ANYONE]),
    }


def lead_gives_to(session: Session, team: Team) -> list[str] | None:
    """The roles this team's Lead gives tasks to; None: anyone on the team."""
    own = (team.handoffs or {}).get("lead_gives_to")
    roles = own if own else workspace_lists(session, team.person_id)["lead_gives_to"]
    return None if ANYONE in roles else list(roles)


def may_brief(session: Session, team: Team) -> bool:
    """Whether the Captain may give this team requests."""
    allowed = workspace_lists(session, team.person_id)["captain_briefs"]
    return allowed == EVERY_TEAM or (team.id in allowed)


def set_workspace(
    session: Session,
    workspace_id: int | None,
    *,
    captain_briefs: list[int] | str | None = None,
    lead_gives_to: list[str] | None = None,
) -> dict[str, Any]:
    stored = _stored(session, workspace_id)
    if captain_briefs is not None:
        if captain_briefs != EVERY_TEAM:
            ids = [int(team_id) for team_id in captain_briefs]
            for team_id in ids:
                team = session.get(Team, team_id)
                if team is None or team.person_id != workspace_id:
                    raise BoardError("The Captain can only brief this workspace's teams.")
            if not ids:
                raise BoardError("The Captain needs at least one team to give requests to.")
            captain_briefs = ids
        stored["captain_briefs"] = captain_briefs
    if lead_gives_to is not None:
        stored["lead_gives_to"] = _clean_roles(session, lead_gives_to)
    session.merge(Setting(key=_key(workspace_id), value=json.dumps(stored)))
    return workspace_lists(session, workspace_id)


def set_team(session: Session, team_id: int, lead_gives_to: list[str] | None) -> Team:
    """A team's own list of roles its Lead gives tasks to, or None: its workspace's."""
    team = session.get(Team, team_id)
    if team is None:
        raise BoardError(f"Team {team_id} does not exist")
    team.handoffs = (
        {"lead_gives_to": _clean_roles(session, lead_gives_to)} if lead_gives_to is not None else {}
    )
    session.add(team)
    return team


def _clean_roles(session: Session, roles: list[str]) -> list[str]:
    if ANYONE in roles:
        return [ANYONE]
    known = {role.name.lower(): role.name for role in session.exec(select(Role))}
    clean = []
    for name in roles:
        role = known.get(str(name).strip().lower())
        if role is None:
            raise BoardError(f"There is no role called {name!r}.")
        clean.append(role)
    if not clean:
        raise BoardError("A Lead needs at least one role to give tasks to.")
    return sorted(set(clean))


def describe(session: Session, team: Team) -> dict[str, Any]:
    roles = lead_gives_to(session, team)
    return {
        "team": team.name,
        "id": team.id,
        "own": bool((team.handoffs or {}).get("lead_gives_to")),
        "lead_gives_to": roles if roles is not None else [ANYONE],
        "briefed": may_brief(session, team),
    }
