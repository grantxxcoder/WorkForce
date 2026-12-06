"""The Captain turns a directive into team briefs; each Lead turns a brief into tasks."""

import logging
from functools import partial
from typing import TypeVar

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import machine
from workforce.agents.prompts import captain_plan_prompt, lead_plan_prompt
from workforce.agents.protocol import CaptainPlan, LeadPlan
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.labels import format_label
from workforce.models import (
    Agent,
    AgentKind,
    Brief,
    Directive,
    Notification,
    PlanStatus,
    Project,
    Role,
    Task,
    TaskStatus,
    Team,
    pk,
)
from workforce.teams import active_teams
from workforce.training import admin
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)
_OPEN_TASK_STATUSES = [status for status in TaskStatus if status is not TaskStatus.DONE]


P = TypeVar("P", Directive, Brief)


class PlanningError(ValueError):
    pass


class Planning:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        chain = ChainOfCommand(session)
        captain = chain.captain()
        jobs: list[Job] = []
        for brief in _open(session, Brief):
            lead = chain.lead_of(brief.team_id)
            jobs.append(
                Job(
                    f"brief:{brief.id}",
                    lead.id if lead else None,
                    partial(self.plan_brief, pk(brief)),
                    brief.urgent,
                )
            )
        for directive in _open(session, Directive):
            jobs.append(
                Job(
                    f"directive:{directive.id}",
                    captain.id if captain else None,
                    partial(self.plan_directive, pk(directive)),
                    directive.urgent,
                )
            )
        return jobs

    # --- Captain: directive -> briefs -------------------------------------------------

    def plan_directive(self, directive_id: int) -> None:
        """Never raises: a directive that cannot be planned is marked failed with the reason."""
        try:
            self._plan_directive(directive_id)
        except Exception as exc:
            log.exception("Planning directive %s failed", directive_id)
            self._fail(Directive, directive_id, exc)

    def _plan_directive(self, directive_id: int) -> None:
        with session_scope(self._engine) as session:
            directive = session.get_one(Directive, directive_id)
            if directive.status is not PlanStatus.OPEN:
                return
            chain = ChainOfCommand(session)
            captain = chain.captain()
            if captain is None or captain.id is None:
                raise PlanningError("There is no Captain to plan this")
            actor = load_actor(session, captain.id)
            prompt = captain_plan_prompt(
                directive.text,
                _describe_teams(session),
                chain.clarifications(directive_id=directive_id),
            )

        plan = self._staff.consult(
            actor, prompt, CaptainPlan, about=f"directive:{directive_id}"
        ).require()

        with session_scope(self._engine) as session:
            directive = session.get_one(Directive, directive_id)
            if plan.decision == "question":
                ChainOfCommand(session).ask(actor.agent, plan.question, directive_id=directive_id)
                directive.status = PlanStatus.CLARIFYING
            elif plan.decision == "standard":
                # A rule for how agents work, not something to deliver: the owner's own
                # words go to the Coach, never the Captain's rewording of them.
                standard = admin.set_standard(session, directive.text)
                directive.status = PlanStatus.PLANNED
                directive.detail = f"Passed to the Coach as standard {standard.id}"
            elif plan.decision == "machine":
                # The owner decides how much of the machine is used; the Captain only
                # passes on the number he named.
                part = machine.set_share(session, f"{plan.machine_percent}%")
                directive.status = PlanStatus.PLANNED
                directive.detail = machine.describe(machine.profile(), part, machine.walls(session))
                # He asked in chat, so he is told at once that it was done.
                session.add(
                    Notification(
                        dedupe_key=f"machine:{directive_id}", text=directive.detail, urgent=True
                    )
                )
            elif plan.decision == "none":
                directive.status = PlanStatus.PLANNED
                directive.detail = f"Nothing to do: {plan.reason}"
            else:
                for assignment in plan.assignments:
                    team = session.exec(select(Team).where(Team.name == assignment.team)).first()
                    if team is None or team.id is None or team.retired:
                        raise PlanningError(f"The Captain named an unknown team: {assignment.team}")
                    session.add(
                        Brief(
                            directive_id=directive_id,
                            team_id=team.id,
                            text=assignment.brief,
                            created_by=actor.label,
                            urgent=directive.urgent,
                        )
                    )
                directive.status = PlanStatus.PLANNED
            session.add(directive)

    # --- Lead: brief -> tasks ---------------------------------------------------------

    def plan_brief(self, brief_id: int) -> None:
        """Never raises: a brief that cannot be planned is marked failed with the reason."""
        try:
            self._plan_brief(brief_id)
        except Exception as exc:
            log.exception("Planning brief %s failed", brief_id)
            self._fail(Brief, brief_id, exc)

    def _plan_brief(self, brief_id: int) -> None:
        with session_scope(self._engine) as session:
            brief = session.get_one(Brief, brief_id)
            if brief.status is not PlanStatus.OPEN:
                return
            chain = ChainOfCommand(session)
            lead = chain.lead_of(brief.team_id)
            if lead is None or lead.id is None:
                raise PlanningError("The team has no Lead to plan this")
            actor = load_actor(session, lead.id)
            prompt = lead_plan_prompt(
                brief.text,
                _describe_roster(session, brief.team_id),
                _describe_open_tasks(session, brief.team_id),
                chain.clarifications(brief_id=brief_id),
            )

        plan = self._staff.consult(actor, prompt, LeadPlan, about=f"brief:{brief_id}").require()

        with session_scope(self._engine) as session:
            brief = session.get_one(Brief, brief_id)
            if plan.decision == "question":
                ChainOfCommand(session).ask(actor.agent, plan.question, brief_id=brief_id)
                brief.status = PlanStatus.CLARIFYING
            elif plan.decision == "none":
                brief.status = PlanStatus.PLANNED
                brief.detail = f"Nothing to do: {plan.reason}"
            else:
                board = Board(session)
                for planned in plan.tasks:
                    assignee = _worker_named(session, brief.team_id, planned.assignee)
                    task = board.create_task(
                        team_id=brief.team_id,
                        title=planned.title,
                        description=planned.description,
                        created_by=actor.label,
                        brief_id=brief_id,
                        urgent=brief.urgent,
                    )
                    assert task.id is not None and assignee.id is not None
                    board.assign(task.id, assignee.id, actor=actor.label)
                    board.transition(task.id, TaskStatus.READY, actor=actor.label)
                brief.status = PlanStatus.PLANNED
            session.add(brief)

    # --- shared -----------------------------------------------------------------------

    def _fail(self, model: type[Directive] | type[Brief], row_id: int, exc: Exception) -> None:
        with session_scope(self._engine) as session:
            row = session.get_one(model, row_id)
            row.status = PlanStatus.FAILED
            row.detail = f"{type(exc).__name__}: {exc}"
            session.add(row)


def _open(session: Session, model: type[P]) -> list[P]:
    query = select(model).where(model.status == PlanStatus.OPEN).order_by(col(model.id))
    return list(session.exec(query))


def _worker_named(session: Session, team_id: int, name: str) -> Agent:
    """The worker a Lead assigned a task to. Reviewers only review, so they are refused."""
    query = (
        select(Agent, Role)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .where(Agent.team_id == team_id, Agent.name == name, Agent.kind == AgentKind.WORKER)
    )
    found = session.exec(query).first()
    if found is None:
        raise PlanningError(
            f"The Lead assigned a task to {name!r}, who is not a worker on the team"
        )
    agent, role = found
    if role.can_review:
        raise PlanningError(
            f"The Lead assigned a task to {format_label(agent, role)}, who only reviews. "
            "Reviews happen automatically and must not be planned as tasks"
        )
    return agent


def _describe_teams(session: Session) -> str:
    chain = ChainOfCommand(session)
    lines = []
    for team in active_teams(session):
        assert team.id is not None
        project = session.get_one(Project, team.project_id)
        lead = chain.lead_of(team.id)
        lines.append(
            f"- {team.name}: a {team.type.value} team on project {project.name} "
            f"({project.repo_owner}/{project.repo_name}); Lead: {lead.name if lead else 'none'}"
        )
    return "\n".join(lines)


def _describe_roster(session: Session, team_id: int) -> str:
    query = (
        select(Agent, Role)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .where(Agent.team_id == team_id, Agent.kind == AgentKind.WORKER)
        .order_by(col(Agent.id))
    )
    return "\n".join(
        f"- {format_label(agent, role)}: {role.purpose}"
        + (" Reviews others' work; do not give them build tasks." if role.can_review else "")
        + (" The only one who may change protected files." if role.config_editor else "")
        for agent, role in session.exec(query)
    )


def _describe_open_tasks(session: Session, team_id: int) -> str:
    query = (
        select(Task)
        .where(Task.team_id == team_id, col(Task.status).in_(_OPEN_TASK_STATUSES))
        .order_by(col(Task.id))
    )
    return "\n".join(
        f"- #{task.id} [{task.status.value}] {task.title}" for task in session.exec(query)
    )
