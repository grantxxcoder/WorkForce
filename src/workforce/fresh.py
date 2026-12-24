"""A fresh start: make the office match the seed file, and clear out what no longer fits.

Run by ``workforce fresh-start``, with everything stopped. What it does, in order:

1. Applies the seed file, so every role, team and agent in it is there and up to date.
2. Removes other people (not the host, not his workspaces) with everything of theirs,
   for good: their Captains, teams, agents and the work those did.
3. Retires every team the seed file does not name. A retired team leaves the office but
   keeps its history; it can be brought back, or deleted for good, from Actions, Teams.
4. Takes off their teams the agents the seed file does not name. They stay on record as
   former agents, so the work they did keeps its author; delete them for good from the
   office whenever you like. Each workspace keeps its own Captain.
5. Deletes roles that nobody has any more and no lesson is about.
6. Cancels work still open that belongs to a retired team or a removed agent.

Kept: training (drills, lessons, standards, results), the host and his workspaces with
their keys and caps, task history, rules of engagement, saved settings such as flows,
and every agent's memory. The office's saved changes (``office.toml``) are rewritten to
hold only what is still true, so a later re-seed does not bring the old office back.
"""

import copy
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session, col, select

from workforce import deletion
from workforce.board.service import Board
from workforce.models import (
    Agent,
    AgentKind,
    Lesson,
    Person,
    Role,
    Task,
    TaskStatus,
    Team,
    pk,
)
from workforce.seed import seed
from workforce.staffing import Overlay, remember_retired
from workforce.teams import key_of

FRESH = "Fresh start"
_OPEN = (TaskStatus.DONE, TaskStatus.CANCELLED)
# Saved office changes carried over, for what is still there.
_ABOUT_TEAMS = (
    "team_flows",
    "team_intakes",
    "team_askings",
    "team_handoffs",
    "team_sizes",
    "renamed",
)
_ABOUT_AGENTS = ("agent_models",)


@dataclass
class Report:
    people_removed: list[str] = field(default_factory=list)
    teams_retired: list[str] = field(default_factory=list)
    agents_removed: list[str] = field(default_factory=list)
    roles_deleted: list[str] = field(default_factory=list)
    tasks_cancelled: int = 0

    def lines(self) -> list[str]:
        said = [
            ("People removed, with everything of theirs", self.people_removed),
            ("Teams retired (history kept)", self.teams_retired),
            ("Agents taken off their teams (history kept)", self.agents_removed),
            ("Roles deleted", self.roles_deleted),
        ]
        out = [f"{title}: {', '.join(names) or 'none'}" for title, names in said]
        return [*out, f"Open tasks cancelled: {self.tasks_cancelled}"]


def fresh_start(session: Session, data: dict[str, Any], old: Overlay, new: Overlay) -> Report:
    """Make the office match ``data`` (a parsed seed file). ``old`` is the office's saved
    changes as they were; ``new`` is where what is still true is written."""
    report = Report()
    seed(session, copy.deepcopy(data))  # the seed takes its entries apart as it goes
    session.flush()
    seeded_teams = {str(team["name"]) for team in data.get("teams", [])}
    seeded_agents = {str(agent["name"]) for agent in data.get("agents", [])}
    seeded_roles = {str(role["name"]) for role in data.get("roles", [])}

    # 2. Other people, with everything of theirs.
    for person in list(session.exec(select(Person))):
        if person.host or person.workspace:
            continue
        theirs = list(session.exec(select(Team).where(Team.person_id == person.id)))
        for team in theirs:
            members = list(session.exec(select(Agent).where(Agent.team_id == team.id)))
            deletion._purge_team(session, team, members)
        own = [
            pk(agent) for agent in session.exec(select(Agent).where(Agent.person_id == person.id))
        ]
        if own:
            deletion._purge(
                session, agent_ids=set(own), task_ids=set(), brief_ids=set(), team_ids=set()
            )
        report.people_removed.append(person.name)
        session.delete(person)
    session.flush()

    # 3. Teams the seed file does not name.
    kept_teams: list[Team] = []
    for team in session.exec(select(Team).order_by(col(Team.id))):
        if key_of(team) in seeded_teams:
            kept_teams.append(team)
        elif not team.retired:
            team.retired = True
            session.add(team)
            report.teams_retired.append(team.name)
    retired = {pk(team) for team in session.exec(select(Team).where(col(Team.retired).is_(True)))}

    # 4. Agents the seed file does not name. A workspace's own Captain stays.
    workspaces = {
        pk(p) for p in session.exec(select(Person).where(col(Person.workspace).is_(True)))
    }
    removed: set[int] = set()
    for agent in session.exec(select(Agent).order_by(col(Agent.id))):
        if agent.name in seeded_agents:
            continue
        if agent.kind is AgentKind.CAPTAIN and agent.person_id in workspaces:
            continue
        if agent.team_id is not None and agent.team_id in retired:
            removed.add(pk(agent))  # leaves with its retired team, history and all
            continue
        if agent.team_id is None and agent.kind is AgentKind.WORKER:
            continue  # already a former agent
        agent.team_id = None
        agent.kind = AgentKind.WORKER  # a former agent, which the office can delete for good
        session.add(agent)
        removed.add(pk(agent))
        report.agents_removed.append(agent.name)

    # 6. Work still open for a retired team or a removed agent.
    for task in session.exec(select(Task)):
        if task.status in _OPEN:
            continue
        if task.team_id in retired or task.assignee_id in removed:
            # Straight to cancelled, with everything stopped: even work an agent was
            # doing when the office was shut is not coming back.
            task.status = TaskStatus.CANCELLED
            task.blocked_reason = FRESH
            session.add(task)
            Board(session).log(task, FRESH, "note", "Cancelled: its team or worker is gone")
            report.tasks_cancelled += 1
    session.flush()

    # 5. Roles nobody has and no lesson is about.
    used = set(session.exec(select(Agent.role_id)).all())
    taught = set(session.exec(select(Lesson.role_id)).all())
    for role in list(session.exec(select(Role))):
        if role.name in seeded_roles or role.id in used or role.id in taught:
            continue
        report.roles_deleted.append(role.name)
        session.delete(role)
    session.flush()

    _rewrite(session, old, new, kept_teams)
    return report


def _rewrite(session: Session, old: Overlay, new: Overlay, kept_teams: list[Team]) -> None:
    """The office's saved changes, holding only what is still true."""
    before = old.read()
    keys = {key_of(team) for team in kept_teams}
    live = {agent.name for agent in session.exec(select(Agent)) if agent.team_id is not None}
    for row in before.get("agents", []):
        # Workspace Captains were made in the office: keep them for a re-seed.
        mine = row.get("kind") == "captain" and row.get("person")
        if mine and session.exec(select(Agent).where(Agent.name == row["name"])).first():
            new.add("agents", dict(row))
    for table in _ABOUT_TEAMS:
        for row in before.get(table, []):
            if row["name"] in keys:
                new.add(table, dict(row))
    for table in _ABOUT_AGENTS:
        for row in before.get(table, []):
            if row["name"] in live:
                new.add(table, dict(row))
    for row in before.get("workspace_settings", []):
        new.add("workspace_settings", dict(row))
    for team in session.exec(select(Team).where(col(Team.retired).is_(True))):
        remember_retired(new, team)
