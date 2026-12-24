"""Recording what agents get wrong on real work, and the lessons added because of it."""

from sqlmodel import Session, col, select

from workforce.labels import agent_label
from workforce.models import (
    LESSON_CHARS,
    Agent,
    AgentKind,
    Incident,
    IncidentStatus,
    Lesson,
    Setting,
    pk,
)

SCOPE, MALFORMED, REVIEW, REJECTED, REPORTED = (
    "scope",
    "malformed",
    "review",
    "rejected",
    "reported",
)
STANDARD = "standard"  # not a failure: a standing instruction from the owner
FROM_THE_OWNER = (REPORTED, STANDARD)  # he asked for these himself, so they always go ahead
_ASKED_UPTO = "training_asked_upto"  # the newest mistake he has asked the Coach to take
_MAX_DETAIL_CHARS = 1500


def report(
    session: Session, agent_id: int, kind: str, detail: str, *, task_id: int | None = None
) -> Incident | None:
    """File an incident, unless the same one is already waiting for the Coach."""
    agent = session.get_one(Agent, agent_id)
    if agent.kind is AgentKind.COACH:
        return None  # the Coach does not train itself
    waiting = select(Incident).where(
        Incident.agent_id == agent_id,
        Incident.kind == kind,
        Incident.task_id == task_id,
        Incident.status == IncidentStatus.OPEN,
    )
    if session.exec(waiting).first() is not None:
        return None
    incident = Incident(
        agent_id=agent_id,
        agent_label=agent_label(session, agent_id),
        kind=kind,
        detail=detail.strip()[:_MAX_DETAIL_CHARS],
        task_id=task_id,
    )
    session.add(incident)
    session.flush()
    return incident


def lessons_for(session: Session, role_id: int) -> list[str]:
    """Every lesson added to a role, oldest first. None is dropped for being old."""
    query = select(Lesson.text).where(Lesson.role_id == role_id).order_by(col(Lesson.id))
    return list(session.exec(query))


class LessonTooLongError(ValueError):
    """A rule longer than a role can be given. It is refused whole, never cut short."""


def add_lesson(session: Session, role_id: int, drill_id: int | None, text: str) -> None:
    rule = text.strip()
    if len(rule) > LESSON_CHARS:
        raise LessonTooLongError(
            f"That rule is {len(rule)} characters; a lesson can be at most {LESSON_CHARS}. "
            "Shorten it or split it into two lessons."
        )
    session.add(Lesson(role_id=role_id, drill_id=drill_id, text=rule))


def asked_upto(session: Session) -> int:
    """With automatic training off: mistakes up to this incident were asked for by the owner."""
    setting = session.get(Setting, _ASKED_UPTO)
    return int(setting.value) if setting else 0


def ask_for_training(session: Session) -> int:
    """The owner wants the Coach to take what agents got wrong so far. Returns how many wait."""
    held = [
        pk(incident)
        for incident in session.exec(
            select(Incident).where(
                Incident.status == IncidentStatus.OPEN,
                col(Incident.kind).not_in(FROM_THE_OWNER),
            )
        )
    ]
    if held:
        session.merge(Setting(key=_ASKED_UPTO, value=str(max(held))))
    return len(held)
