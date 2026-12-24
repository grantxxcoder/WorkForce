"""The Captain turns a directive into team briefs; each Lead turns a brief into tasks."""

import logging
from dataclasses import replace
from functools import partial
from typing import TypeVar

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import handoffs, intake, machine
from workforce.agents.prompts import advise_prompt, captain_plan_prompt, lead_plan_prompt
from workforce.agents.protocol import Advice, CaptainPlan, LeadPlan, PlannedTask
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.labels import agents_called, format_label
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
from workforce.routing import Part, RoutingError, describe_limits, route
from workforce.teams import active_teams
from workforce.training import admin
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)
_OPEN_TASK_STATUSES = [status for status in TaskStatus if status is not TaskStatus.DONE]


P = TypeVar("P", Directive, Brief)


REPLANS = 1  # times a Lead may put a refused plan right


class PlanningError(ValueError):
    pass


class Planning:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        chain = ChainOfCommand(session)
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
            captain = chain.captain(directive.person_id)  # each person's own Captain plans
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
            whose = directive.person_id
            straight = intake.receiver(session, whose)
            if straight != intake.CAPTAIN:
                # This workspace sends its requests straight to one team's Lead.
                straight_to = session.get_one(Team, straight)
                session.add(
                    Brief(
                        directive_id=directive_id,
                        team_id=pk(straight_to),
                        text=directive.text,
                        created_by="you",
                        urgent=directive.urgent,
                    )
                )
                directive.status = PlanStatus.PLANNED
                directive.detail = f"Sent straight to {straight_to.name}"
                session.add(directive)
                return
            captain = chain.captain(whose)
            if captain is None or captain.id is None:
                raise PlanningError("There is no Captain to plan this")
            actor = load_actor(session, captain.id)
            prompt = captain_plan_prompt(
                directive.text,
                _describe_teams(session, whose),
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
                    if not handoffs.may_brief(session, team):
                        raise PlanningError(
                            f"The Captain may not give requests to {assignment.team}; this "
                            "workspace's flows leave it out"
                        )
                    if team.person_id != directive.person_id:
                        # A Captain commands only the teams of the person it answers to.
                        raise PlanningError(
                            f"The Captain named a team that is someone else's: {assignment.team}"
                        )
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
            feedback = brief.feedback
        self._gather_advice(brief_id)
        refused = f"You sent it back. The owner said: {feedback}" if feedback else ""
        for attempt in range(1 + REPLANS):
            try:
                return self._plan_brief_once(brief_id, refused)
            except (PlanningError, RoutingError) as exc:
                # The Lead gets one chance to put a plan right before anyone else hears of it.
                if attempt == REPLANS:
                    raise
                refused = str(exc)

    def _plan_brief_once(self, brief_id: int, refused: str) -> None:
        with session_scope(self._engine) as session:
            brief = session.get_one(Brief, brief_id)
            if brief.status is not PlanStatus.OPEN:
                return
            chain = ChainOfCommand(session)
            lead = chain.lead_of(brief.team_id)
            if lead is None or lead.id is None:
                raise PlanningError("The team has no Lead to plan this")
            actor = load_actor(session, lead.id)
            team = session.get_one(Team, brief.team_id)
            path = intake.team_path(session, team)
            most = int(intake.row(path, intake.PLAN).get("max_tasks") or 0)
            asked = "\n\n".join(
                part
                for part in (
                    brief.text,
                    intake.notes_for_lead(brief),
                    f"Plan at most {most} task{'s' if most != 1 else ''}." if most else "",
                )
                if part
            )
            prompt = lead_plan_prompt(
                asked,
                _describe_roster(session, brief.team_id),
                _describe_open_tasks(session, brief.team_id),
                chain.clarifications(brief_id=brief_id),
                refused,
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
                least_busy = intake.row(path, intake.ASSIGN).get("how") == "least_busy"
                made = []
                for planned in plan.tasks:
                    shares = _shares(session, brief.team_id, planned, least_busy=least_busy)
                    for title, description, part in shares:
                        task = board.create_task(
                            team_id=brief.team_id,
                            title=title,
                            description=description,
                            created_by=actor.label,
                            brief_id=brief_id,
                            urgent=brief.urgent,
                            files=part.files,
                        )
                        board.assign(pk(task), pk(part.agent), actor=actor.label)
                        made.append(task)
                # Counted once the work is shared out: one planned task given to two people
                # is two tasks on the board. Nothing starts until both rules are met.
                if most and len(made) > most:
                    raise PlanningError(
                        f"The plan makes {len(made)} tasks once shared out between people; "
                        f"this team plans at most {most}"
                    )
                waits = intake.wants_approval(path, brief, len(made))
                brief.feedback = ""
                if waits:
                    # The team's flow says the owner sees the plan before any work starts.
                    brief.plan_round += 1
                    plan_ref = f"{brief_id}.{brief.plan_round}"
                    brief.status = PlanStatus.AWAITING_APPROVAL
                    brief.detail = f"{len(made)} task(s) wait for your yes"
                    session.add(
                        Notification(
                            dedupe_key=f"plan:{plan_ref}",  # one per plan, even if redone
                            text=f"{team.name} planned brief #{brief_id} into {len(made)} "
                            "task(s), waiting for your yes: "
                            + "; ".join(task.title for task in made)
                            + f". Approve with /plan-ok {plan_ref} or change it with "
                            f"/plan-redo {plan_ref} <what to change>.",
                            person_id=team.person_id,
                        )
                    )
                else:
                    for task in made:
                        board.transition(pk(task), TaskStatus.READY, actor=actor.label)
                    brief.status = PlanStatus.PLANNED
            session.add(brief)

    def _gather_advice(self, brief_id: int) -> None:
        """Those the team's flow names look at the request before its Lead plans it. Each
        is asked once; what they said is kept with the brief."""
        with session_scope(self._engine) as session:
            brief = session.get_one(Brief, brief_id)
            team = session.get_one(Team, brief.team_id)
            asked = {note.get("step") for note in brief.notes or []}
            todo = []
            for step in intake.advisers(intake.team_path(session, team)):
                if step["id"] in asked or not intake.holds(step, brief):
                    continue
                who = intake.adviser_for(session, team, step["role"])
                if who is None:
                    continue  # nobody has the role: the Lead plans without it
                prompt = advise_prompt(brief.text, step["does"], team.name)
                # They read the team's own project, whoever they are (the Architect has none).
                project = session.get_one(Project, team.project_id)
                actor = replace(load_actor(session, pk(who)), project=project)
                todo.append((step, actor, prompt))
            whose = team.person_id
        for step, actor, prompt in todo:
            try:
                # Paid for by the workspace whose request it is, on its own key.
                said = self._staff.consult(
                    actor, prompt, Advice, about=f"brief:{brief_id}", charge_to=whose
                ).require()
                text = said.advice.strip()
            except Exception as exc:  # one adviser failing does not stop the plan
                log.warning("Advice on brief %s failed", brief_id, exc_info=True)
                text = f"(could not look at it: {type(exc).__name__})"
            with session_scope(self._engine) as session:
                brief = session.get_one(Brief, brief_id)
                note = {"step": step["id"], "role": step["role"], "text": text}
                brief.notes = [*(brief.notes or []), note]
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


def _shares(
    session: Session, team_id: int, planned: PlannedTask, *, least_busy: bool = False
) -> list[tuple[str, str, Part]]:
    """A planned task as (title, description, whose) for each person it goes to.

    With files named, code decides who; the Lead's choice is kept when that person may
    change them all. With none named, the Lead's choice stands, as before.
    """
    if not planned.files:
        if not planned.assignee:
            raise PlanningError(f"The task {planned.title!r} names neither files nor a person")
        agent = _worker_named(session, team_id, planned.assignee)
        return [(planned.title, planned.description, Part(agent, ()))]
    named = planned.assignee and not least_busy  # least busy: code picks, by load
    preferred = _worker_named(session, team_id, planned.assignee) if named else None
    parts = route(session, team_id, planned.files, preferred)
    if len(parts) == 1:
        return [(planned.title, planned.description, parts[0])]
    return [
        (
            f"{planned.title} ({number} of {len(parts)})",
            f"{planned.description}\n\nThis task is shared. Your part: change only "
            f"{', '.join(part.files)}. A teammate has the other files.",
            part,
        )
        for number, part in enumerate(parts, start=1)
    ]


def _worker_named(session: Session, team_id: int, name: str) -> Agent:
    """The worker a Lead assigned a task to. Reviewers only review, so they are refused."""
    workers = [a for a in agents_called(session, name, team_id) if a.kind is AgentKind.WORKER]
    if len(workers) != 1:
        raise PlanningError(
            f"The Lead assigned a task to {name!r}, who is not one worker on the team"
        )
    agent = workers[0]
    role = session.get_one(Role, agent.role_id)
    allowed = handoffs.lead_gives_to(session, session.get_one(Team, team_id))
    if allowed is not None and role.name not in allowed:
        raise PlanningError(
            f"The Lead assigned a task to {format_label(agent, role)}, but this team's Lead "
            f"gives tasks only to: {', '.join(allowed)}"
        )
    if role.can_review:
        raise PlanningError(
            f"The Lead assigned a task to {format_label(agent, role)}, who only reviews. "
            "Reviews happen automatically and must not be planned as tasks"
        )
    return agent


def _describe_teams(session: Session, person_id: int | None = None) -> str:
    """The teams a Captain may brief: those of the person it answers to."""
    chain = ChainOfCommand(session)
    lines = []
    for team in active_teams(session):
        assert team.id is not None
        if team.person_id != person_id or not handoffs.may_brief(session, team):
            continue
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
    limits = describe_limits(session, team_id)
    return "\n".join(
        f"- {format_label(agent, role)}: {role.purpose}"
        + (f" May change: {limits[pk(agent)]}." if pk(agent) in limits else "")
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
