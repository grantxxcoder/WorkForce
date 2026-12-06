"""What the owner can do about training, and the report he reads."""

from sqlmodel import Session, col, select

from workforce.board.service import BoardError, NotFoundError
from workforce.chain import ChainOfCommand
from workforce.labels import OWNER, agent_label, agents_called
from workforce.models import (
    Agent,
    CoachDrill,
    Incident,
    IncidentStatus,
    Lesson,
    Retraining,
    RetrainingStatus,
    Role,
    TeamReview,
    pk,
)
from workforce.training import incidents
from workforce.training.workflow import MAX_ROUNDS, coach_of, enrol

_SHOWN = 160


def report_incident(
    session: Session, agent_name: str, what: str, task_id: int | None = None
) -> Incident:
    """The owner reports something an agent got wrong."""
    if not what.strip():
        raise BoardError("Say what went wrong")
    agent = _agent(session, agent_name)
    incident = incidents.report(session, pk(agent), incidents.REPORTED, what, task_id=task_id)
    if incident is None:
        raise BoardError("Nothing filed: that is the Coach, or this is already waiting")
    return incident


def retrain(session: Session, agent_name: str, drill_key: str, condition: str = "") -> Retraining:
    """Make an agent take a drill again, optionally adding a condition to its role first."""
    drill = _drill(session, drill_key)
    agent = _agent(session, agent_name, owing=pk(drill))
    if condition.strip():
        incidents.add_lesson(session, agent.role_id, pk(drill), condition)
    return enrol(session, pk(drill), pk(agent), ordered_by=OWNER)


def remove_drill(session: Session, drill_key: str) -> CoachDrill:
    """Take a Coach-written drill out of the fitness test. Past results are kept."""
    drill = _drill(session, drill_key)
    drill.active = False
    session.add(drill)
    return drill


def set_standard(session: Session, text: str) -> Incident:
    """A standing instruction from the owner for how agents work or write.

    The Captain passes it to the Coach, who adds it to the roles it covers and drills
    every agent in them.
    """
    if not text.strip():
        raise BoardError("Say what the standard is")
    captain = ChainOfCommand(session).captain()
    if captain is None or coach_of(session) is None:
        raise BoardError("A standard needs a Captain to pass it on and a Coach to apply it")
    standard = Incident(
        agent_id=pk(captain), agent_label=OWNER, kind=incidents.STANDARD, detail=text.strip()
    )
    session.add(standard)
    session.flush()
    return standard


def settled(session: Session, incident: Incident) -> bool:
    """True once nothing more will happen for this incident without the owner."""
    if incident.status is IncidentStatus.OPEN:
        return False
    waiting = (RetrainingStatus.DUE, RetrainingStatus.COACHING)
    for drill in _drills_of(session, incident):
        owed = [r for r in _retrainings(session, drill) if r.status in waiting]
        reviews = [r for r in _reviews(session, drill) if not r.done]
        if owed or reviews:
            return False
    return True


def incident_report(session: Session, incident: Incident) -> str:
    if incident.kind == incidents.STANDARD:
        lines = [f"Standard {incident.id}: {_short(incident.detail)}"]
    else:
        lines = [
            f"Incident {incident.id}: {incident.agent_label}, {incident.kind}",
            f"What broke: {_short(incident.detail)}",
        ]
    drills = _drills_of(session, incident)
    if incident.status is IncidentStatus.OPEN:
        lines.append("Waiting for the Coach.")
    elif not drills:
        lines.append(f"No drill: {incident.outcome}")
    elif incident.outcome:
        lines.append(incident.outcome)
    for drill in drills:
        removed = "" if drill.active else " (removed)"
        lines.append(f"New drill{removed}: {drill.key}. {drill.title}")
        for retraining in _retrainings(session, drill):
            lines.append("  " + _result(session, retraining, drill))
        lines += [f"  {review.decision}" for review in _reviews(session, drill) if review.done]
    return "\n".join(lines)


def training_report(session: Session, limit: int = 10) -> str:
    query = select(Incident).order_by(col(Incident.id).desc()).limit(limit)
    found = list(session.exec(query))[::-1]
    if not found:
        return "No incidents have been reported."
    return "\n\n".join(incident_report(session, incident) for incident in found)


def _result(session: Session, retraining: Retraining, drill: CoachDrill) -> str:
    who = agent_label(session, retraining.agent_id)
    by = f"asked by {retraining.ordered_by}"
    status = retraining.status
    if status is RetrainingStatus.PASSED:
        return f"{who}: PASSED ({by})"
    if status is RetrainingStatus.FAILED:
        name = f'"{who.split(" (")[0]}"'
        return (
            f"{who}: FAILED after {retraining.rounds} of {MAX_ROUNDS} rounds: "
            f"{_short(retraining.detail)}\n"
            f'    needs you: workforce retrain {name} {drill.key} --condition "..."'
        )
    waiting = "with the Coach" if status is RetrainingStatus.COACHING else "at next free moment"
    return f"{who}: due, {waiting} ({by})"


def _short(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _SHOWN else flat[: _SHOWN - 1] + "…"


def _drills_of(session: Session, incident: Incident) -> list[CoachDrill]:
    query = select(CoachDrill).where(CoachDrill.incident_id == incident.id)
    return list(session.exec(query.order_by(col(CoachDrill.id))))


def _retrainings(session: Session, drill: CoachDrill) -> list[Retraining]:
    query = select(Retraining).where(Retraining.drill_id == drill.id)
    return list(session.exec(query.order_by(col(Retraining.id))))


def _reviews(session: Session, drill: CoachDrill) -> list[TeamReview]:
    query = select(TeamReview).where(TeamReview.drill_id == drill.id)
    return list(session.exec(query.order_by(col(TeamReview.id))))


def _agent(session: Session, name: str, owing: int | None = None) -> Agent:
    """Whoever the words mean. Several people can share a role: the one who failed the
    drill named by ``owing`` is preferred; otherwise any holder will do, as training is
    by role."""
    found = agents_called(session, name)
    if not found:
        raise NotFoundError(f"There is nobody called {name!r}")
    if owing is not None:
        failed = select(Retraining.agent_id).where(
            Retraining.drill_id == owing, Retraining.status == RetrainingStatus.FAILED
        )
        behind = set(session.exec(failed))
        found = [agent for agent in found if agent.id in behind] or found
    return found[0]


def _drill(session: Session, key: str) -> CoachDrill:
    drill = session.exec(select(CoachDrill).where(CoachDrill.key == key.strip())).first()
    if drill is None:
        raise NotFoundError(f"There is no Coach drill called {key!r}; see workforce training")
    return drill


def lessons_report(session: Session) -> str:
    """Every rule added to a role by the Coach, a standard or the owner, newest last."""
    rows = session.exec(
        select(Lesson, Role)
        .join(Role, col(Role.id) == col(Lesson.role_id))
        .order_by(col(Lesson.id))
    ).all()
    if not rows:
        return "No lessons have been added to any role."
    # "#6", not "6.": chat apps renumber anything that looks like a numbered list.
    return "\n".join(f"#{lesson.id} {role.name}: {lesson.text}" for lesson, role in rows)


def add_owner_lesson(session: Session, role_name: str, text: str) -> Role:
    """The owner adds a rule to a role himself."""
    if not text.strip():
        raise BoardError("Say what the rule is")
    wanted = role_name.strip().lower()
    role = next((r for r in session.exec(select(Role)) if r.name.lower() == wanted), None)
    if role is None:
        known = ", ".join(sorted(r.name for r in session.exec(select(Role))))
        raise NotFoundError(f"There is no role called {role_name.strip()!r}. Roles: {known}")
    incidents.add_lesson(session, pk(role), None, text)
    return role


def remove_lesson(session: Session, lesson_id: int) -> Lesson:
    lesson = session.get(Lesson, lesson_id)
    if lesson is None:
        raise NotFoundError(f"There is no lesson {lesson_id}; see the list of lessons")
    session.delete(lesson)
    return lesson


def is_drill(session: Session, key: str) -> bool:
    return session.exec(select(CoachDrill).where(CoachDrill.key == key)).first() is not None
