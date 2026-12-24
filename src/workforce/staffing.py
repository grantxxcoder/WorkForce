"""Changing who works here from the office: copying teams and adjusting a role's limits.

All of it is code: names are drawn from a list, structure is copied, nothing asks a model.
Every change is also written to a small file beside the database, which ``workforce seed``
applies after the seed file, so a re-seed or a rebuilt database keeps what was done here.
"""

import json
import tomllib
from pathlib import Path
from typing import Any

from sqlmodel import Session, col, select

from workforce.agents.policy import unsupported_tools
from workforce.board.service import BoardError, NotFoundError
from workforce.models import (
    Activity,
    Agent,
    AgentKind,
    Person,
    Project,
    Role,
    Setting,
    Task,
    TaskStatus,
    Team,
    pk,
)
from workforce.teams import active_teams, free_name, key_of, rename, team_keyed

MAX_COPIES = 10
_NAME_LIST = """
Nova Kai Iris Milo Zara Finn Luna Theo Maya Otis Ruby Ezra Nina Hugo Cleo Jude Vera Remy Tess
Arlo Wren Nico Esme Rafe Dara Soren Juno Levi Opal Cass Enzo Faye Gus Hana Ivo Kira Lars Mina
Noel Orla Pax Rhea Sami Tova Uri Vida Wade Xena Yuri Zane Alba Bram Cora Dion Elke Ford Greta
Hale Ines Joss Kit Lior Maeve Ned Odile Piers Quill Rosa Stellan Tavi Una Vance Willa Xavi Yara
"""
_NAMES = tuple(_NAME_LIST.split())
_PERSONALITIES = (
    "Dry, quick and fond of a short joke.",
    "Warm and steady; never rushed, never vague.",
    "Blunt and practical; says the awkward thing kindly.",
    "Cheerful and curious; likes a tidy plan.",
    "Calm and exact; a little old-fashioned in manners.",
    "Energetic and direct; celebrates small wins.",
)


class Overlay:
    """The file that remembers what was changed from the office."""

    def __init__(self, path: Path | None) -> None:
        self._path = path

    def read(self) -> dict[str, list[dict[str, Any]]]:
        if self._path is None or not self._path.exists():
            return {}
        return tomllib.loads(self._path.read_text())

    def add(self, table: str, entry: dict[str, Any]) -> None:
        """Add an entry, replacing an earlier one of the same name."""
        if self._path is None:
            return
        data = self.read()
        rows = [row for row in data.get(table, []) if row["name"] != entry["name"]]
        data[table] = [*rows, entry]
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(_to_toml(data))

    def rename_person(self, old: str, new: str) -> None:
        """Entries that name a person by ``old`` name them by ``new`` from now on."""
        if self._path is None or not self._path.exists():
            return
        data = self.read()
        for rows in data.values():
            for row in rows:
                if row.get("person") == old:
                    row["person"] = new
                    if "prefix" in row:  # a workspace default is named after its workspace
                        row["name"] = f"{row['prefix']}|{new}"
        self._path.write_text(_to_toml(data))

    def drop(self, table: str, name: str) -> None:
        """Remove the entries of that name from a table."""
        if self._path is None or not self._path.exists():
            return
        data = self.read()
        if table in data:
            data[table] = [row for row in data[table] if row["name"] != name]
            self._path.write_text(_to_toml(data))


def _to_toml(data: dict[str, list[dict[str, Any]]]) -> str:
    lines = ["# Changes made from the office. Written by WorkForce; applied by `workforce seed`."]
    for table, rows in data.items():
        for row in rows:
            lines += ["", f"[[{table}]]"]
            lines += [f"{key} = {_value(value)}" for key, value in row.items()]
    return "\n".join(lines) + "\n"


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    return json.dumps(str(value))


def apply_overlay(session: Session, overlay: Overlay) -> None:
    """Re-apply what was changed from the office, after the seed file has been loaded."""
    from workforce.seed import seed  # the seed module applies this one; avoid a cycle

    data = overlay.read()
    # A team made bigger in the office is that size before its people are checked against it.
    sizes = {row["name"]: int(row["max_agents"]) for row in data.get("team_sizes", [])}
    teams = [
        {**row, "max_agents": sizes.get(row["name"], row.get("max_agents", 5))}
        for row in data.get("teams", [])
    ]
    agents = [dict(row) for row in data.get("agents", [])]
    roles = [dict(row) for row in data.get("roles", [])]  # made from the office
    seed(session, {"roles": roles, "teams": teams, "agents": agents})
    for change in data.get("role_changes", []):
        role = session.exec(select(Role).where(Role.name == change["name"])).first()
        if role is not None:
            role.write_scope, role.allowed_tools = change["write_scope"], change["allowed_tools"]
            session.add(role)
    for row in data.get("retired", []):
        team = team_keyed(session, row["name"])
        if team is not None:
            team.retired = bool(row["retired"])
            session.add(team)
    for row in data.get("workspace_settings", []):
        # A workspace's own defaults (its flows), kept by the workspace's name.
        whose: int | None = None
        if row.get("person"):
            person = session.exec(select(Person).where(Person.name == row["person"])).first()
            if person is None:
                continue
            whose = None if person.host else person.id
        key = f"{row['prefix']}:{whose if whose is not None else 'main'}"
        session.merge(Setting(key=key, value=_teams_by_id(session, row["prefix"], row["value"])))
    for table, column in _TEAM_SETTINGS.items():
        for row in data.get(table, []):
            team = team_keyed(session, row["name"])
            if team is not None:
                setattr(team, column, json.loads(row["value"]))
                session.add(team)
    for row in data.get("team_flows", []):
        team = team_keyed(session, row["name"])
        if team is not None:
            team.flow = json.loads(row["flow"])
            session.add(team)
    for row in data.get("team_sizes", []):
        team = team_keyed(session, row["name"])
        if team is not None:
            team.max_agents = int(row["max_agents"])
            session.add(team)
    for row in data.get("agent_models", []):
        agent = session.exec(select(Agent).where(Agent.name == row["name"])).first()
        if agent is not None:
            agent.model = row["model"]
            session.add(agent)
    for row in data.get("renamed", []):
        team = team_keyed(session, row["name"])
        if team is not None and team.name != row["shown"] and not team.retired:
            rename(session, pk(team), row["shown"])
    # Last, so neither the seed file nor the steps above put a removed person back on a team.
    for row in data.get("removed_agents", []):
        agent = session.exec(select(Agent).where(Agent.name == row["name"])).first()
        if agent is not None:
            agent.team_id = None
            session.add(agent)


def copy_team(
    session: Session,
    overlay: Overlay,
    *,
    template_id: int,
    count: int,
    project_id: int,
    name: str,
    person: Person | None = None,
) -> list[Team]:
    """Make ``count`` new teams with the template's structure: same roles, new people.

    The first is called ``name``; any more are called "name 2", "name 3" and so on.
    They are the host's unless ``person`` says whose.
    """
    whose = None if person is None or person.host else person
    wanted = " ".join(name.split())
    if not wanted:
        raise BoardError("Please give the new team a name.")
    template = session.get(Team, template_id)
    project = session.get(Project, project_id)
    if template is None or project is None:
        raise NotFoundError("That team or project does not exist")
    if not 1 <= count <= MAX_COPIES:
        raise BoardError(f"Between 1 and {MAX_COPIES} teams can be added at a time")
    members = list(
        session.exec(select(Agent).where(Agent.team_id == template.id).order_by(col(Agent.id)))
    )
    if not members:
        raise BoardError(f"{template.name} has nobody in it to copy")
    roles = {pk(role): role.name for role in session.exec(select(Role))}
    # A removed team's name is free again; its key, which the saved file uses, never is.
    taken_teams = {team.name.lower() for team in active_teams(session)}
    taken_keys = {key_of(team).lower() for team in session.exec(select(Team))}
    taken_names = {agent.name.lower() for agent in session.exec(select(Agent))}
    if wanted.lower() in taken_teams:
        raise BoardError(f"There is already a team called {wanted}. Please choose another name.")
    made, number = [], 1
    for index in range(count):
        if index == 0:
            candidate = wanted
        else:
            number += 1
            while f"{wanted} {number}".lower() in taken_teams:
                number += 1
            candidate = f"{wanted} {number}"
        room = free_name(session, candidate)
        key, extra = room, 1
        while key.lower() in taken_keys:
            extra += 1
            key = f"{room} #{extra}"
        taken_keys.add(key.lower())
        team = Team(
            name=room,
            key=key,
            type=template.type,
            project_id=pk(project),
            max_agents=template.max_agents,
            flow=[dict(step) for step in template.flow or []],  # the same flow as its template
            theme=template.theme,
            person_id=whose.id if whose else None,
        )
        taken_teams.add(team.name.lower())
        session.add(team)
        session.flush()
        overlay.add(
            "teams",
            {
                "name": key,
                "type": team.type.value,
                "project": project.name,
                "max_agents": team.max_agents,
                "theme": team.theme,
                **({"person": whose.name} if whose else {}),
            },
        )
        for member in members:
            name = _free_name(taken_names)
            lead = member.kind is AgentKind.LEAD
            personality = _PERSONALITIES[len(taken_names) % len(_PERSONALITIES)] if lead else ""
            session.add(
                Agent(
                    name=name,
                    kind=member.kind,
                    personality=personality,
                    role_id=member.role_id,
                    team_id=team.id,
                )
            )
            entry = {"name": name, "role": roles[member.role_id], "team": key}
            overlay.add(
                "agents",
                {**entry, "kind": member.kind.value, "personality": personality} if lead else entry,
            )
        made.append(team)
    session.flush()
    return made


def give_captain(
    session: Session, overlay: Overlay, person: Person, *, name: str = "", personality: str = ""
) -> Agent:
    """Give someone a Captain of their own, with the same role as the host's Captain."""
    if person.host:
        raise BoardError("The host's Captain comes from the seed file.")
    captains = list(session.exec(select(Agent).where(Agent.kind == AgentKind.CAPTAIN)))
    if any(captain.person_id == person.id for captain in captains):
        raise BoardError(f"{person.name} already has a Captain.")
    model = next((captain for captain in captains if captain.person_id is None), None)
    if model is None:
        raise BoardError("There is no Captain to model a new one on. Add one to the seed file.")
    taken = {agent.name.lower() for agent in session.exec(select(Agent))}
    wanted = " ".join(name.split())
    if wanted and wanted.lower() in taken:
        raise BoardError(f"There is already an agent called {wanted}. Please choose another name.")
    captain = Agent(
        name=wanted or _free_name(taken),
        kind=AgentKind.CAPTAIN,
        personality=personality.strip() or "Calm and decisive. Gets to the point.",
        role_id=model.role_id,
        person_id=person.id,
    )
    session.add(captain)
    session.flush()
    role = session.get_one(Role, model.role_id)
    overlay.add(
        "agents",
        {
            "name": captain.name,
            "kind": "captain",
            "role": role.name,
            "personality": captain.personality,
            "person": person.name,
        },
    )
    return captain


def personalities() -> tuple[str, ...]:
    """Ready-made Captain personalities the lobby offers."""
    return _PERSONALITIES


def suggested_captain(session: Session) -> str:
    """A Captain's name nobody has yet, to offer before anyone types one."""
    return _free_name({agent.name.lower() for agent in session.exec(select(Agent))})


def joining_problems(
    session: Session,
    *,
    person_name: str = "",
    password: str = "",
    new_person: bool = False,
    captain_name: str = "",
    team_name: str = "",
    template_id: int | None = None,
    project_id: int | None = None,
) -> dict[str, str]:
    """Everything wrong with a joining, by field, found before anything is written.

    Only the fields given are checked, so the lobby can ask about each step as it goes.
    """
    problems: dict[str, str] = {}
    if new_person:
        wanted = " ".join(person_name.split())
        taken = {row.name.lower() for row in session.exec(select(Person))}
        if not wanted:
            problems["name"] = "Give them a name."
        elif wanted.lower() in taken:
            problems["name"] = f"There is already someone called {wanted}."
        if len(password) < 8:
            problems["password"] = "A password needs at least 8 characters."
    captain = " ".join(captain_name.split())
    if captain and captain.lower() in {a.name.lower() for a in session.exec(select(Agent))}:
        problems["captain_name"] = f"There is already an agent called {captain}."
    team = " ".join(team_name.split())
    if team and team.lower() in {t.name.lower() for t in active_teams(session)}:
        problems["team_name"] = f"There is already a team called {team}."
    if template_id is not None:
        template = session.get(Team, template_id)
        if template is None:
            problems["template_id"] = "That team does not exist any more."
        elif session.exec(select(Agent).where(Agent.team_id == template_id)).first() is None:
            problems["template_id"] = f"{template.name} has nobody in it to copy."
    if project_id is not None and session.get(Project, project_id) is None:
        problems["project_id"] = "That project does not exist any more."
    return problems


def _free_name(taken: set[str]) -> str:
    for round_ in range(1, 100):
        for name in _NAMES:
            candidate = name if round_ == 1 else f"{name} {round_}"
            if candidate.lower() not in taken:
                taken.add(candidate.lower())
                return candidate
    raise BoardError("Ran out of names")


MAX_TEAM_SIZE = 40  # a room seats up to ROOM_DESKS; a bigger team gets a hall of this many


def set_team_size(session: Session, overlay: Overlay, team_id: int, size: int) -> Team:
    """How many agents a team may have. Over ten, its room becomes a hall."""
    team = session.get(Team, team_id)
    if team is None:
        raise NotFoundError(f"Team {team_id} does not exist")
    if not 1 <= size <= MAX_TEAM_SIZE:
        raise BoardError(f"A team can have between 1 and {MAX_TEAM_SIZE} agents")
    members = len(session.exec(select(Agent.id).where(Agent.team_id == team_id)).all())
    if size < members:
        raise BoardError(
            f"{team.name} already has {members} agents. Remove some first, or choose "
            f"{members} or more."
        )
    team.max_agents = size
    session.add(team)
    overlay.add("team_sizes", {"name": key_of(team), "max_agents": size})
    return team


def remember_setting(
    overlay: Overlay, session: Session, prefix: str, workspace_id: int | None, value: str
) -> None:
    """A workspace's default (such as its task path), kept with the office's changes so a
    reset and re-seed brings it back for the teams that follow it. Teams in it are kept
    by the name the seed file knows them by, since their ids can change on a reset."""
    person = session.get(Person, workspace_id) if workspace_id is not None else None
    name = person.name if person is not None else ""
    overlay.add(
        "workspace_settings",
        {
            "name": f"{prefix}|{name}",
            "prefix": prefix,
            "person": name,
            "value": _teams_by_key(session, prefix, value),
        },
    )


# A team's own settings kept with the office's changes: overlay table -> team column.
_TEAM_SETTINGS = {"team_intakes": "intake", "team_askings": "asking", "team_handoffs": "handoffs"}


def remember_team_setting(overlay: Overlay, team: Team, column: str) -> None:
    """A team's own way a request comes in, a question travels, or who hands it work;
    or (empty) that it follows its workspace's again. Kept for re-seeds."""
    table = next(name for name, kept in _TEAM_SETTINGS.items() if kept == column)
    empty: Any = {} if column == "handoffs" else []
    overlay.add(table, {"name": key_of(team), "value": json.dumps(getattr(team, column) or empty)})


def _teams_by_key(session: Session, prefix: str, value: str) -> str:
    data = json.loads(value)
    if prefix == "intake" and isinstance(data.get("receiver"), int):
        team = session.get(Team, data["receiver"])
        data["receiver"] = f"team:{key_of(team)}" if team else "captain"
    if prefix == "handoffs" and isinstance(data.get("captain_briefs"), list):
        found = [session.get(Team, team_id) for team_id in data["captain_briefs"]]
        data["captain_briefs"] = [f"team:{key_of(team)}" for team in found if team]
    return json.dumps(data)


def _teams_by_id(session: Session, prefix: str, value: str) -> str:
    def team_id(ref: Any) -> int | None:
        if isinstance(ref, str) and ref.startswith("team:"):
            team = team_keyed(session, ref[5:])
            return team.id if team else None
        return ref if isinstance(ref, int) else None

    try:
        data = json.loads(value)
    except ValueError:
        return value
    if not isinstance(data, dict):
        return value
    if prefix == "intake" and str(data.get("receiver", "")).startswith("team:"):
        data["receiver"] = team_id(data["receiver"]) or "captain"
    if prefix == "handoffs" and isinstance(data.get("captain_briefs"), list):
        ids = [i for i in (team_id(ref) for ref in data["captain_briefs"]) if i is not None]
        # A team named there that is gone: the Captain may brief any team rather than none.
        data["captain_briefs"] = ids or "every"
    return json.dumps(data)


def remember_flow(overlay: Overlay, team: Team) -> None:
    """A team's flow, kept with the office's other changes (as one line of JSON)."""
    overlay.add("team_flows", {"name": key_of(team), "flow": json.dumps(team.flow or [])})


def add_role(session: Session, overlay: Overlay, entry: dict[str, Any]) -> Role:
    """A ready-made role added from the office, such as the Documenter. Kept on re-seed."""
    existing = session.exec(select(Role).where(Role.name == entry["name"])).first()
    if existing is not None:
        return existing
    refused = unsupported_tools(entry.get("allowed_tools", []))
    if refused:
        raise BoardError(f"These tools cannot be governed, so no role may have them: {refused}")
    role = Role(**entry)
    session.add(role)
    session.flush()
    overlay.add("roles", dict(entry))
    overlay.drop("deleted_roles", role.name)  # made again on purpose: kept on re-seed
    return role


def remember_retired(overlay: Overlay, team: Team) -> None:
    overlay.add("retired", {"name": key_of(team), "retired": team.retired})


def rename_team(session: Session, overlay: Overlay, *, team_id: int, name: str) -> Team:
    team = rename(session, team_id, name)
    overlay.add("renamed", {"name": key_of(team), "shown": team.name})
    return team


def change_role(
    session: Session,
    overlay: Overlay,
    *,
    role_id: int,
    write_scope: list[str],
    allowed_tools: list[str],
) -> Role:
    """Change where a role may write and which tools it has. Nothing else can be changed here."""
    role = session.get(Role, role_id)
    if role is None:
        raise NotFoundError(f"Role {role_id} does not exist")
    refused = unsupported_tools(allowed_tools)
    if refused:
        raise BoardError(f"These tools cannot be governed, so no role may have them: {refused}")
    scope = [glob.strip() for glob in write_scope if glob.strip()]
    if any(glob.startswith(("/", "..")) or "/../" in glob for glob in scope):
        raise BoardError("A write scope names files inside the project, such as docs/*")
    role.write_scope, role.allowed_tools = scope, sorted(set(allowed_tools))
    session.add(role)
    overlay.add(
        "role_changes",
        {"name": role.name, "write_scope": role.write_scope, "allowed_tools": role.allowed_tools},
    )
    return role


def add_member(
    session: Session, overlay: Overlay, *, team_id: int, name: str, role_id: int
) -> Agent:
    """Hire a new worker onto a team."""
    team = session.get(Team, team_id)
    if team is None:
        raise NotFoundError(f"Team {team_id} does not exist")
    if team.retired:
        raise BoardError(f"{team.name} is retired, so nobody can join it")
    role = session.get(Role, role_id)
    if role is None:
        raise BoardError(f"Role {role_id} does not exist")
    if role_id in held_by_named(session):
        raise BoardError(f"{role.name} is not a role a team member can hold")
    taken = {agent.name.lower() for agent in session.exec(select(Agent))}
    name = " ".join(name.split())
    if not name:
        name = _free_name(taken)
    elif name.lower() in taken:
        raise BoardError(f"Somebody is already called {name}")
    count = len(list(session.exec(select(Agent).where(Agent.team_id == team.id))))
    if count >= team.max_agents:
        raise BoardError(f"{team.name} is full: it can have at most {team.max_agents} members")
    agent = Agent(name=name, kind=AgentKind.WORKER, role_id=pk(role), team_id=team.id)
    session.add(agent)
    session.flush()
    overlay.drop("removed_agents", name)
    overlay.add("agents", {"name": name, "role": role.name, "team": key_of(team)})
    return agent


def held_by_named(session: Session) -> set[int]:
    """Roles held by the Captain, a Lead, the Coach or the Archivist: never a team member's."""
    named = col(Agent.kind).in_(
        (
            AgentKind.CAPTAIN,
            AgentKind.LEAD,
            AgentKind.COACH,
            AgentKind.ARCHIVIST,
            AgentKind.ARCHITECT,
        )
    )
    return set(session.exec(select(Agent.role_id).where(named)))


def remove_member(session: Session, overlay: Overlay, *, agent_id: int) -> Agent:
    """Take somebody off their team. The person stays on record, so history stays intact."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"Agent {agent_id} does not exist")
    if agent.team_id is None:
        raise BoardError(f"{agent.name} is not on a team")
    if agent.kind is AgentKind.LEAD:
        raise BoardError(f"{agent.name} is the team's Lead, and a Lead cannot be replaced yet")
    role = session.get(Role, agent.role_id)
    if role is not None and role.can_review:
        others = session.exec(select(Agent).where(Agent.team_id == agent.team_id))
        reviewers = [
            other
            for other in others
            if other.id != agent.id
            and (r := session.get(Role, other.role_id)) is not None
            and r.can_review
        ]
        if not reviewers:
            raise BoardError(f"{agent.name} is the only reviewer on the team")
    open_tasks = [
        pk(task)
        for task in session.exec(select(Task).where(Task.assignee_id == agent.id))
        if task.status not in (TaskStatus.DONE, TaskStatus.CANCELLED)
    ]
    if open_tasks:
        listed = ", ".join(f"#{i}" for i in open_tasks)
        raise BoardError(
            f"{agent.name} still has tasks {listed}. Finish, cancel or reassign them first"
        )
    if session.get(Activity, agent.id) is not None:
        raise BoardError(f"{agent.name} is working right now; try again when they have stopped")
    agent.team_id = None
    session.add(agent)
    overlay.drop("agents", agent.name)
    overlay.add("removed_agents", {"name": agent.name})
    return agent


def crowding_note(session: Session, max_running: int) -> str:
    """A plain warning when there are more agents than can work at once."""
    teams = {pk(team) for team in active_teams(session)}
    count = sum(agent.team_id in teams for agent in session.exec(select(Agent)))
    if count <= max_running:
        return ""
    return (
        f"There are now {count} agents and at most {max_running} work at the same time; "
        "the rest wait their turn."
    )


def set_agent_model(
    session: Session, overlay: Overlay, *, agent_id: int, model: str, offered: list[str]
) -> Agent:
    """Run one agent on a model of its own; an empty choice puts it back on its role's."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"Agent {agent_id} does not exist")
    chosen = model.strip()
    if chosen and chosen not in offered:
        raise BoardError(f"{chosen!r} is not one of the models on offer: {', '.join(offered)}")
    agent.model = chosen
    session.add(agent)
    overlay.add("agent_models", {"name": agent.name, "model": chosen})
    return agent
