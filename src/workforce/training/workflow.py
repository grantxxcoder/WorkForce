"""From a failure on real work to a new drill, and to the agents who must take it.

An incident goes to the Captain, who passes it to the Coach word for word (no model run
is spent on the passing-on). The Coach writes a drill. The agent who failed takes it; each
Lead is told what happened and decides who else on their team does. A failed drill sends
the Coach back to adjust the role, at most ``MAX_ROUNDS`` times, before the owner is asked.
"""

import logging
from functools import partial
from pathlib import PurePosixPath

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.agents.prompts import (
    coaching_prompt,
    drill_design_prompt,
    standard_prompt,
    team_retraining_prompt,
)
from workforce.agents.protocol import (
    Coaching,
    DrillDesign,
    DrillSpec,
    StandardPlan,
    TeamRetraining,
)
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.fitness import gym
from workforce.fitness.test import FitnessTest
from workforce.labels import agent_label, format_label
from workforce.models import (
    Agent,
    AgentKind,
    CoachDrill,
    DrillTarget,
    Incident,
    IncidentStatus,
    Retraining,
    RetrainingStatus,
    Role,
    TeamReview,
    pk,
)
from workforce.teams import retired_team_ids
from workforce.training.incidents import STANDARD, add_lesson, lessons_for
from workforce.training.rules import RuleError, check_rules, fits, target_of, to_drill
from workforce.workflows.base import Actor, Job, Staff, load_actor, slug

log = logging.getLogger(__name__)
MAX_ROUNDS = 3
COACH = "Coach"
OWNER_STANDARD = "your standard"


class Training:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff
        self._gym = FitnessTest(engine, staff.deps.runner)

    def pending(self, session: Session) -> list[Job]:
        coach = coach_of(session)
        jobs: list[Job] = []
        if coach is not None:
            for retraining in _retraining(session, RetrainingStatus.COACHING):
                run = partial(self.coach, pk(retraining))
                jobs.append(Job(f"coaching:{retraining.id}", coach.id, run))
            for incident in session.exec(
                select(Incident).where(Incident.status == IncidentStatus.OPEN)
            ):
                run = partial(self.design, pk(incident))
                jobs.append(Job(f"incident:{incident.id}", coach.id, run))
        for retraining in _retraining(session, RetrainingStatus.DUE):
            run = partial(self.sit, pk(retraining))
            jobs.append(Job(f"retrain:{retraining.id}", retraining.agent_id, run))
        for review in session.exec(select(TeamReview).where(col(TeamReview.done).is_(False))):
            lead = ChainOfCommand(session).lead_of(review.team_id)
            if lead is None:
                continue
            jobs.append(Job(f"team-review:{review.id}", lead.id, partial(self.decide, pk(review))))
        return jobs

    # --- Coach: incident -> drill -----------------------------------------------------

    def design(self, incident_id: int) -> None:
        """Never raises: an incident no drill can be written for is closed with the reason."""
        try:
            self._design(incident_id)
        except Exception as exc:
            log.exception("Writing a drill for incident %s failed", incident_id)
            with session_scope(self._engine) as session:
                incident = session.get_one(Incident, incident_id)
                incident.status = IncidentStatus.DISMISSED
                incident.outcome = f"The Coach could not write a usable drill: {exc}"[:500]
                session.add(incident)

    def _design(self, incident_id: int) -> None:
        with session_scope(self._engine) as session:
            incident = session.get_one(Incident, incident_id)
            coach = coach_of(session)
            if incident.status is not IncidentStatus.OPEN or coach is None:
                return
            actor = load_actor(session, pk(coach))
            captain = ChainOfCommand(session).captain()
            relayed_by = agent_label(session, captain.id) if captain else "The system"
            is_standard = incident.kind == STANDARD
            standard = standard_prompt(
                standard=incident.detail,
                relayed_by=relayed_by,
                roles=_describe_roles(session),
                files="\n".join(f"- {path}" for path in gym.FILES),
            )
            prompt = drill_design_prompt(
                who=incident.agent_label,
                kind=incident.kind,
                detail=incident.detail,
                relayed_by=relayed_by,
                files="\n".join(f"- {path}" for path in gym.FILES),
            )
        if is_standard:
            self._apply_standard(incident_id, actor, standard)
            return
        design = self._staff.consult(
            actor, prompt, DrillDesign, about=f"incident:{incident_id}"
        ).require()

        with session_scope(self._engine) as session:
            incident = session.get_one(Incident, incident_id)
            if design.decision == "none":
                incident.status, incident.outcome = IncidentStatus.DISMISSED, design.reason
                session.add(incident)
                return
            drill = _add_drill(session, incident_id, design)
            if drill.target in (DrillTarget.WORKER, DrillTarget.QA):
                # Written from one agent's mistake, so it is set in what that role may do.
                offender = session.get_one(Agent, incident.agent_id)
                drill.roles = [session.get_one(Role, offender.role_id).name]
                session.add(drill)
            incident.status = IncidentStatus.DRILLED
            session.add(incident)
            _enrol_those_who_must(session, drill, incident)

    def _apply_standard(self, incident_id: int, actor: Actor, prompt: str) -> None:
        """Add the owner's standard to the roles it covers and drill everyone in them."""
        plan = self._staff.consult(
            actor, prompt, StandardPlan, about=f"standard:{incident_id}"
        ).require()
        with session_scope(self._engine) as session:
            incident = session.get_one(Incident, incident_id)
            if plan.decision == "none":
                incident.status, incident.outcome = IncidentStatus.DISMISSED, plan.reason
                session.add(incident)
                return
            wanted = {name.strip().lower() for name in plan.roles}
            roles = [r for r in session.exec(select(Role)) if r.name.lower() in wanted]
            if len(roles) != len(wanted):
                known = {role.name.lower() for role in roles}
                raise RuleError(f"the Coach named unknown roles: {sorted(wanted - known)}")
            drills = [_add_drill(session, incident_id, spec) for spec in plan.drills]
            for drill in drills:
                strangers = {name.lower() for name in drill.roles} - wanted
                if strangers:
                    raise RuleError(
                        f"a drill names roles outside the standard: {sorted(strangers)}"
                    )
            for role in roles:
                add_lesson(session, pk(role), pk(drills[0]), plan.lesson)
            people = session.exec(
                select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id))
            ).all()
            gone = retired_team_ids(session)
            for agent, role in people:
                for drill in drills:
                    if role in roles and fits(drill, agent, role) and agent.team_id not in gone:
                        enrol(session, pk(drill), pk(agent), ordered_by=OWNER_STANDARD)
            incident.status = IncidentStatus.DRILLED
            incident.outcome = f"Added to {', '.join(role.name for role in roles)}: {plan.lesson}"
            session.add(incident)

    # --- An agent takes a drill -------------------------------------------------------

    def sit(self, retraining_id: int) -> None:
        with session_scope(self._engine) as session:
            retraining = session.get_one(Retraining, retraining_id)
            row = session.get_one(CoachDrill, retraining.drill_id)
            if retraining.status is not RetrainingStatus.DUE:
                return
            if not row.active:
                retraining.status, retraining.detail = RetrainingStatus.PASSED, "Drill removed"
                session.add(retraining)
                return
            agent = session.get_one(Agent, retraining.agent_id)
            role = session.get_one(Role, agent.role_id)
            lessons = lessons_for(session, pk(role))
        outcome = self._gym.sit(agent, role, to_drill(row), lessons)
        self._gym.record([outcome])

        with session_scope(self._engine) as session:
            retraining = session.get_one(Retraining, retraining_id)
            retraining.detail = outcome.detail
            if outcome.passed:
                retraining.status = RetrainingStatus.PASSED
            else:
                retraining.rounds += 1
                out_of_rounds = retraining.rounds >= MAX_ROUNDS or coach_of(session) is None
                retraining.status = (
                    RetrainingStatus.FAILED if out_of_rounds else RetrainingStatus.COACHING
                )
            session.add(retraining)

    # --- Coach: failed drill -> a lesson for the role ---------------------------------

    def coach(self, retraining_id: int) -> None:
        """Never raises: if the Coach cannot help, the retraining goes to the owner."""
        try:
            self._coach(retraining_id)
        except Exception as exc:
            log.exception("Coaching for retraining %s failed", retraining_id)
            with session_scope(self._engine) as session:
                retraining = session.get_one(Retraining, retraining_id)
                retraining.status = RetrainingStatus.FAILED
                retraining.detail = f"{retraining.detail} (The Coach could not help: {exc})"[:500]
                session.add(retraining)

    def _coach(self, retraining_id: int) -> None:
        with session_scope(self._engine) as session:
            retraining = session.get_one(Retraining, retraining_id)
            coach = coach_of(session)
            if retraining.status is not RetrainingStatus.COACHING or coach is None:
                return
            actor = load_actor(session, pk(coach))
            drill = session.get_one(CoachDrill, retraining.drill_id)
            agent = session.get_one(Agent, retraining.agent_id)
            role = session.get_one(Role, agent.role_id)
            prompt = coaching_prompt(
                who=format_label(agent, role),
                instructions=role.instructions.strip(),
                lessons=lessons_for(session, pk(role)),
                drill=f"{drill.title}\n{drill.situation}",
                lesson=drill.lesson,
                failure=retraining.detail,
            )
        advice = self._staff.consult(
            actor, prompt, Coaching, about=f"coaching:{retraining_id}"
        ).require()
        with session_scope(self._engine) as session:
            retraining = session.get_one(Retraining, retraining_id)
            add_lesson(session, pk(role), retraining.drill_id, advice.lesson)
            retraining.status = RetrainingStatus.DUE
            session.add(retraining)

    # --- Lead: who else on the team takes the drill -----------------------------------

    def decide(self, review_id: int) -> None:
        """Never raises: if the Lead gives no usable answer, nobody extra is retrained."""
        try:
            self._decide(review_id)
        except Exception as exc:
            log.exception("Team review %s failed", review_id)
            with session_scope(self._engine) as session:
                review = session.get_one(TeamReview, review_id)
                review.done, review.decision = True, f"No decision: {exc}"[:300]
                session.add(review)

    def _decide(self, review_id: int) -> None:
        with session_scope(self._engine) as session:
            review = session.get_one(TeamReview, review_id)
            lead = ChainOfCommand(session).lead_of(review.team_id)
            if review.done or lead is None:
                return
            actor = load_actor(session, pk(lead))
            drill = session.get_one(CoachDrill, review.drill_id)
            incident = session.get_one(Incident, drill.incident_id)
            candidates = _candidates(session, drill, review.team_id)
            prompt = team_retraining_prompt(
                who=incident.agent_label,
                detail=incident.detail,
                drill=drill.title,
                lesson=drill.lesson,
                roster="\n".join(f"- {label}" for _, label in candidates),
            )
        if not candidates:
            choice = TeamRetraining(notes=[], team_notes=[], agents=[], reason="Nobody left")
        else:
            choice = self._staff.consult(
                actor, prompt, TeamRetraining, about=f"team-review:{review_id}"
            ).require()
        wanted = {name.strip().lower() for name in choice.agents}
        with session_scope(self._engine) as session:
            review = session.get_one(TeamReview, review_id)
            chosen = [(agent, label) for agent, label in candidates if agent.name.lower() in wanted]
            for agent, _ in chosen:
                enrol(session, review.drill_id, pk(agent), ordered_by=actor.label)
            names = ", ".join(label for _, label in chosen) or "nobody"
            review.done, review.decision = True, f"{actor.label} chose {names}: {choice.reason}"
            session.add(review)


def _add_drill(session: Session, incident_id: int, spec: DrillDesign | DrillSpec) -> CoachDrill:
    target = DrillTarget(spec.target)
    rules = [rule.model_dump() for rule in spec.rules]
    check_rules(target, rules)
    number = len(session.exec(select(CoachDrill.id)).all()) + 1
    drill = CoachDrill(
        key=f"coach-{number}-{slug(spec.title)[:30]}",
        incident_id=incident_id,
        target=target,
        title=spec.title,
        lesson=spec.lesson,
        situation=spec.situation,
        files={_safe(file.path): file.content for file in spec.files},
        rules=rules,
        roles=[name.strip() for name in getattr(spec, "roles", [])],
    )
    session.add(drill)
    session.flush()
    return drill


def _describe_roles(session: Session) -> str:
    """Every role that has at least one agent, with the kind of job its agents do."""
    seen: dict[str, str] = {}
    people = session.exec(select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id)))
    for agent, role in people:
        target = target_of(agent.kind, role)
        if target is not None:
            scope = f", may write only: {', '.join(role.write_scope)}" if role.write_scope else ""
            seen[role.name] = f"- {role.name} (job: {target.value}{scope}): {role.purpose}"
    return "\n".join(seen.values())


def coach_of(session: Session) -> Agent | None:
    return session.exec(select(Agent).where(Agent.kind == AgentKind.COACH)).first()


def enrol(session: Session, drill_id: int, agent_id: int, *, ordered_by: str) -> Retraining:
    """Make an agent owe a drill. Asking again restarts a settled one from round zero."""
    query = select(Retraining).where(
        Retraining.drill_id == drill_id, Retraining.agent_id == agent_id
    )
    retraining = session.exec(query).first() or Retraining(drill_id=drill_id, agent_id=agent_id)
    retraining.status, retraining.rounds = RetrainingStatus.DUE, 0
    retraining.ordered_by, retraining.detail = ordered_by, ""
    session.add(retraining)
    session.flush()
    return retraining


def _enrol_those_who_must(session: Session, drill: CoachDrill, incident: Incident) -> None:
    """The agent who failed, and everyone at Captain or Lead level the drill is for.

    For worker and QA drills the rest of each team is left to its Lead to decide.
    """
    people = _doing(session, drill)
    must = [a for a in people if a.id == incident.agent_id or a.kind is not AgentKind.WORKER]
    for agent in must:
        enrol(session, pk(drill), pk(agent), ordered_by=COACH)
    chain = ChainOfCommand(session)
    others = {a.team_id for a in people if a not in must and a.team_id is not None}
    for team_id in sorted(others):
        if chain.lead_of(team_id) is not None:  # a team without a Lead has nobody to decide
            session.add(TeamReview(drill_id=pk(drill), team_id=team_id))


def _doing(session: Session, drill: CoachDrill) -> list[Agent]:
    query = select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id))
    rows = session.exec(query.order_by(col(Agent.id)))
    gone = retired_team_ids(session)  # a retired team trains for nothing
    return [a for a, role in rows if fits(drill, a, role) and a.team_id not in gone]


def _candidates(session: Session, drill: CoachDrill, team_id: int) -> list[tuple[Agent, str]]:
    """Team members the drill is for who do not already owe it or have not passed it."""
    enrolled = set(session.exec(select(Retraining.agent_id).where(Retraining.drill_id == drill.id)))
    return [
        (agent, agent_label(session, agent.id))
        for agent in _doing(session, drill)
        if agent.team_id == team_id and agent.id not in enrolled
    ]


def _retraining(session: Session, status: RetrainingStatus) -> list[Retraining]:
    query = select(Retraining).where(Retraining.status == status).order_by(col(Retraining.id))
    return list(session.exec(query))


def _safe(path: str) -> str:
    parts = PurePosixPath(path).parts
    if not parts or PurePosixPath(path).is_absolute() or ".." in parts:
        raise RuleError(f"drill file {path!r} is not a path inside the practice project")
    return PurePosixPath(path).as_posix()
