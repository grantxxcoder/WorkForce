"""Load projects, teams, roles and agents from a TOML file. Safe to run repeatedly."""

import tomllib
from pathlib import Path
from typing import Any, TypeVar

from sqlmodel import Session, SQLModel, func, select

from workforce.agents.policy import unsupported_tools
from workforce.models import Agent, Project, Role, Team

T = TypeVar("T", bound=SQLModel)


class SeedError(ValueError):
    pass


def seed_from_file(session: Session, path: Path) -> None:
    seed(session, tomllib.loads(path.read_text()))


def seed(session: Session, data: dict[str, Any]) -> None:
    for entry in data.get("projects", []):
        _upsert(session, Project, entry)
    for entry in data.get("teams", []):
        project = _require(session, Project, entry.pop("project"))
        _upsert(session, Team, {**entry, "project_id": project.id})
    for entry in data.get("roles", []):
        refused = unsupported_tools(entry.get("allowed_tools", []))
        if refused:
            raise SeedError(f"Role {entry['name']!r} grants ungoverned tools: {refused}")
        _upsert(session, Role, entry)
    for entry in data.get("agents", []):
        role = _require(session, Role, entry.pop("role"))
        team = _require(session, Team, entry.pop("team"))
        _upsert(session, Agent, {**entry, "role_id": role.id, "team_id": team.id})
        headcount = session.exec(
            select(func.count()).select_from(Agent).where(Agent.team_id == team.id)
        ).one()
        if headcount > team.max_agents:
            raise SeedError(f"Team {team.name!r} is capped at {team.max_agents} agents")


def _require(session: Session, model: type[T], name: str) -> T:
    found = session.exec(select(model).where(model.name == name)).first()  # type: ignore[attr-defined]
    if found is None:
        raise SeedError(f"{model.__name__} {name!r} is not defined")
    return found


def _upsert(session: Session, model: type[T], values: dict[str, Any]) -> T:
    existing = session.exec(select(model).where(model.name == values["name"])).first()  # type: ignore[attr-defined]
    row = existing or model()
    for key, value in model.model_validate(values).model_dump(exclude={"id"}).items():
        setattr(row, key, value)
    session.add(row)
    session.flush()
    return row
