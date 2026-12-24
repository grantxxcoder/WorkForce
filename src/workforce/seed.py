"""Load projects, teams, roles and agents from a TOML file. Safe to run repeatedly."""

import tomllib
from pathlib import Path
from typing import Any, TypeVar

from sqlmodel import Session, SQLModel, select

from workforce import people, teams
from workforce.agents.policy import ANY_SITE, unsupported_tools
from workforce.board.service import BoardError
from workforce.models import Agent, AgentKind, Person, Project, Role, Team

T = TypeVar("T", bound=SQLModel)


class SeedError(ValueError):
    pass


# Serve the whole company, so they belong to no team.
COMPANY_WIDE = (
    AgentKind.CAPTAIN,
    AgentKind.COACH,
    AgentKind.ARCHIVIST,
    AgentKind.ARCHITECT,
)


def seed_from_file(session: Session, path: Path) -> None:
    seed(session, tomllib.loads(path.read_text()))


def seed(session: Session, data: dict[str, Any]) -> None:
    for entry in data.get("people", []):
        _person(session, entry)
    for entry in data.get("projects", []):
        _upsert(session, Project, entry)
    for entry in data.get("teams", []):
        project = _require(session, Project, entry.pop("project"))
        whose = _whose(session, entry.pop("person", None))
        _upsert_team(session, {**entry, "project_id": project.id, "person_id": whose})
    for entry in data.get("roles", []):
        refused = unsupported_tools(entry.get("allowed_tools", []))
        if refused:
            raise SeedError(f"Role {entry['name']!r} grants ungoverned tools: {refused}")
        if entry.get("internet") and not entry.get("web_domains"):
            # Safe unless the owner says otherwise: an open web is never the silent default.
            raise SeedError(
                f"Role {entry['name']!r} may use the internet but lists no web_domains. "
                'List the sites it may read, such as web_domains = ["arxiv.org"], or write '
                f'web_domains = ["{ANY_SITE}"] if you really mean any public site.'
            )
        _upsert(session, Role, entry)
    for entry in data.get("agents", []):
        role = _require(session, Role, entry.pop("role"))
        team_name = entry.pop("team", None)
        team = _team(session, team_name) if team_name else None
        kind = AgentKind(entry.get("kind", AgentKind.WORKER))
        if (kind in COMPANY_WIDE) != (team is None):
            raise SeedError(
                f"Agent {entry['name']!r}: the Captain, the Coach, the Archivist and the"
                " Architect have no team; all others do"
            )
        # Someone in a team is whoever's the team is; only a teamless agent names a person.
        whose = _whose(session, entry.pop("person", None))
        if whose is not None and team is not None:
            raise SeedError(
                f"Agent {entry['name']!r} is in a team, so it belongs to whoever the team "
                "does. Put person on the team instead."
            )
        values = {**entry, "role_id": role.id, "team_id": team.id if team else None}
        _upsert(session, Agent, {**values, "person_id": whose})
    _check_structure(session)


def _person(session: Session, entry: dict[str, Any]) -> None:
    """Someone named in the seed file exists from then on. A password is never kept in
    the file: the host sets it in the office."""
    name = " ".join(str(entry["name"]).split())
    found = session.exec(select(Person).where(Person.name == name)).first()
    if found is None:
        found = people.add(session, name)
    if "rank" in entry:
        found.rank = int(entry["rank"])
        session.add(found)


def _whose(session: Session, name: str | None) -> int | None:
    """The person a seed entry names. None, or the host by name, is the host."""
    if not name:
        return None
    found = session.exec(select(Person).where(Person.name == name)).first()
    if found is None:
        raise SeedError(
            f"Nobody called {name!r}: add them under [[people]] in the seed file, or in the "
            "office under Actions, People."
        )
    return None if found.host else found.id


def _check_structure(session: Session) -> None:
    agents = list(session.exec(select(Agent)))
    captains = [agent.person_id for agent in agents if agent.kind is AgentKind.CAPTAIN]
    if len(captains) != len(set(captains)):
        raise SeedError("There can be only one Captain for each person")
    for kind in (AgentKind.COACH, AgentKind.ARCHIVIST, AgentKind.ARCHITECT):
        if sum(agent.kind is kind for agent in agents) > 1:
            raise SeedError(f"There can be only one {kind.value.title()}")
    for team in session.exec(select(Team)):
        members = [agent for agent in agents if agent.team_id == team.id]
        if len(members) > team.max_agents:
            raise SeedError(f"Team {team.name!r} is capped at {team.max_agents} agents")
        if sum(agent.kind is AgentKind.LEAD for agent in members) > 1:
            raise SeedError(f"Team {team.name!r} can have only one Lead")


def _team(session: Session, key: str) -> Team:
    found = teams.team_keyed(session, key)
    if found is None:
        raise SeedError(f"Team {key!r} is not defined")
    return found


def _upsert_team(session: Session, values: dict[str, Any]) -> Team:
    """Teams are matched by the name the seed file gave them first, so a room the owner
    has renamed in the office is updated, not made a second time, and keeps its new name."""
    key = values["name"]
    existing = teams.team_keyed(session, key)
    if existing is not None:
        values = {**values, "name": existing.name}
        # Never smaller than the people it has: a team made bigger in the office keeps
        # them, and the office's saved size is applied right after this.
        members = len(session.exec(select(Agent.id).where(Agent.team_id == existing.id)).all())
        values["max_agents"] = max(int(values.get("max_agents", 5)), members)
    else:
        try:
            teams.free_name(session, key)
        except BoardError as exc:
            raise SeedError(f"Team {key!r}: {exc}") from exc
    team = _upsert(session, Team, values)
    team.key = key
    session.add(team)
    session.flush()
    return team


def _require(session: Session, model: type[T], name: str) -> T:
    found = session.exec(select(model).where(model.name == name)).first()  # type: ignore[attr-defined]
    if found is None:
        raise SeedError(f"{model.__name__} {name!r} is not defined")
    return found


def _upsert(session: Session, model: type[T], values: dict[str, Any]) -> T:
    existing = session.exec(select(model).where(model.name == values["name"])).first()  # type: ignore[attr-defined]
    row = existing or model()
    checked = model.model_validate(values).model_dump(exclude={"id"})
    # An existing row keeps whatever the seed file does not mention, such as a team's
    # theme or paused state, which are chosen while the system runs.
    for key, value in checked.items():
        if existing is None or key in values:
            setattr(row, key, value)
    session.add(row)
    session.flush()
    return row
