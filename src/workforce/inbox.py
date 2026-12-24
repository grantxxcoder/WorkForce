"""The owner's inbox: everything waiting on him in one list, and what he has decided.

Nothing here decides anything. Each item names the kind of thing it is, so the office
knows which answers to offer; the answers themselves go through the owner's desk, the
same as from chat. An item leaves the list when the thing it is about is settled, from
wherever that was done.
"""

from datetime import datetime
from typing import Any

from sqlmodel import Session, col, select

from workforce import people as persons
from workforce.chain import ChainOfCommand
from workforce.labels import OWNER, agent_label
from workforce.models import (
    Brief,
    CoachDrill,
    Project,
    Question,
    QuestionStatus,
    Retraining,
    RetrainingStatus,
    Task,
    TaskEvent,
    Team,
    pk,
)
from workforce.owner import OwnerDesk
from workforce.packages import service as packages

QUESTION, PACKAGE, PLAN, SIGNOFF, BLOCKED, FAILED_REQUEST, FAILED_BRIEF, TRAINING = (
    "question",
    "package",
    "plan",
    "signoff",
    "blocked",
    "failed_request",
    "failed_brief",
    "training",
)
# The order they are shown in: what stops work first.
KINDS = {
    QUESTION: "Questions",
    PACKAGE: "Packages",
    PLAN: "Plans waiting for your yes",
    SIGNOFF: "To sign off",
    BLOCKED: "Blocked",
    FAILED_REQUEST: "Requests that could not be planned",
    FAILED_BRIEF: "Briefs that could not be planned",
    TRAINING: "Training",
}
_HISTORY = 60
_SHORT = 400


def waiting(session: Session, person_id: int | None = None) -> list[dict[str, Any]]:
    """Everything that waits for one person (the host, if nobody is named), grouped by
    kind, oldest first within a kind."""
    desk = OwnerDesk(session, person_id).inbox()
    chain = ChainOfCommand(session)
    projects = _Projects(session)
    items: list[dict[str, Any]] = []

    for question in desk.questions:
        subject = chain.subject_of(question)
        package = packages.pending_for(session, question)
        item = _item(
            PACKAGE if package else QUESTION,
            pk(package) if package else pk(question),
            title=f"Add {packages.spec(package)}?" if package else _short(question.text, 120),
            who=agent_label(session, subject.asker_id),
            about=chain.about(question),
            why=question.text,
            project=projects.of_question(subject),
            at=question.created_at,
        )
        if package:
            item["why"] = package.reason
            item["facts"] = package.facts
        items.append(item)

    owner = OwnerDesk(session, person_id)
    for brief in desk.plans_waiting:
        tasks = owner.plan_tasks(pk(brief))
        items.append(
            _item(
                PLAN,
                pk(brief),
                title=_short(brief.text, 120),
                who=projects.team(brief.team_id),
                about=f"plan {brief.id}.{brief.plan_round}: {len(tasks)} task(s)",
                round=brief.plan_round,
                why="\n".join(
                    f"- {task.title} ({agent_label(session, task.assignee_id)})"
                    if task.assignee_id
                    else f"- {task.title}"
                    for task in tasks
                ),
                project=projects.of_team(brief.team_id),
                at=brief.created_at,
            )
        )
    for task in desk.awaiting_signoff:
        items.append(
            _item(
                SIGNOFF,
                pk(task),
                title=task.title,
                who=agent_label(session, task.assignee_id) if task.assignee_id else "",
                about=f"task #{task.id}",
                why=task.summary,
                project=projects.name(task.project_id),
                at=task.updated_at,
                link=task.pr_url or "",
                cost_usd=round(task.cost_usd, 2),
            )
        )
    for task in desk.blocked:
        items.append(
            _item(
                BLOCKED,
                pk(task),
                title=task.title,
                who=agent_label(session, task.assignee_id) if task.assignee_id else "",
                about=f"task #{task.id}",
                why=task.blocked_reason or task.last_failure,
                project=projects.name(task.project_id),
                at=task.updated_at,
                link=task.pr_url or "",
                cost_usd=round(task.cost_usd, 2),
            )
        )
    for directive in desk.failed_directives:
        items.append(
            _item(
                FAILED_REQUEST,
                pk(directive),
                title=_short(directive.text, 120),
                who="The Captain",
                about=f"your request #{directive.id}",
                why=directive.detail,
                project=None,
                at=directive.created_at,
            )
        )
    for brief in desk.failed_briefs:
        items.append(
            _item(
                FAILED_BRIEF,
                pk(brief),
                title=_short(brief.text, 120),
                who=projects.team(brief.team_id),
                about=f"brief #{brief.id}",
                why=brief.detail,
                project=projects.of_team(brief.team_id),
                at=brief.created_at,
            )
        )
    stuck = select(Retraining, CoachDrill).join(
        CoachDrill, col(CoachDrill.id) == col(Retraining.drill_id)
    )
    for owed, drill in session.exec(
        stuck.where(Retraining.status == RetrainingStatus.FAILED).order_by(col(Retraining.id))
    ):
        # Training is the host's to look after, whoever's agent is stuck.
        if not drill.active or person_id is not None:
            continue
        items.append(
            _item(
                TRAINING,
                pk(owed),
                title=f"Still failing the drill: {drill.title}",
                who=agent_label(session, owed.agent_id),
                about=f"{owed.rounds} rounds with the Coach",
                why=owed.detail,
                project=None,
                at=None,
            )
        )
    order = list(KINDS)
    return sorted(items, key=lambda item: order.index(item["kind"]))


def stuck_in_training(session: Session) -> list[str]:
    """The lines chat and the terminal add to their inbox, so every count agrees."""
    return [
        f"Stuck in training: {item['who']}, {item['title']}: {item['why']}"
        for item in waiting(session)
        if item["kind"] == TRAINING
    ]


def decided(
    session: Session, limit: int = _HISTORY, person_id: int | None = None
) -> list[dict[str, Any]]:
    """What one person has already settled, newest first: the record of their decisions."""
    entries: list[dict[str, Any]] = []
    projects = _Projects(session)
    events = session.exec(
        select(TaskEvent, Task)
        .join(Task, col(Task.id) == col(TaskEvent.task_id))
        .where(TaskEvent.actor == OWNER, col(TaskEvent.kind).in_(("status", "feedback")))
        .order_by(col(TaskEvent.id).desc())
        .limit(limit)
    )
    for event, task in events:
        said = _decision(event)
        if said and persons.owns_team(session, person_id, task.team_id):
            entries.append(
                {
                    "at": event.created_at.isoformat(),
                    "what": said,
                    "about": f"task #{task.id}: {task.title}",
                    "project": projects.name(task.project_id),
                }
            )
    answered = session.exec(
        select(Question)
        .where(Question.status == QuestionStatus.ANSWERED, Question.answered_by == OWNER)
        .where(col(Question.answered_at).is_not(None))
        .order_by(col(Question.answered_at).desc())
        .limit(limit)
    )
    chain = ChainOfCommand(session)
    for question in answered:
        when = question.answered_at
        assert when is not None
        if not persons.owns_agent(session, person_id, chain.subject_of(question).asker_id):
            continue
        entries.append(
            {
                "at": when.isoformat(),
                "what": f"Answered: {_short(question.answer, 200)}",
                "about": f"{_short(question.text, 160)} ({chain.about(question)})",
                "project": projects.of_question(chain.subject_of(question)),
            }
        )
    entries.sort(key=lambda entry: entry["at"], reverse=True)
    return entries[:limit]


def _decision(event: TaskEvent) -> str:
    """One of the owner's entries in a task's history, in plain words; "" if not a decision."""
    if event.kind == "feedback":
        return f"Sent back: {_short(event.detail, 200)}"
    change, _, note = event.detail.partition(": ")
    if change.endswith("-> done"):
        return "Approved and merged"
    if change.endswith("-> cancelled"):
        if note.lower().startswith("dropped"):
            return note  # "Dropped by the owner", "Dropped from the office"
        return f"Dropped: {note}" if note else "Dropped"
    if note == "Retry":
        return "Sent to be tried again"
    return ""  # "Changes requested" is already told by its feedback entry


def _item(kind: str, number: int, *, at: datetime | None, **fields: Any) -> dict[str, Any]:
    fields["why"] = _short(fields.get("why") or "", _SHORT)
    return {
        "key": f"{kind}:{number}",
        "kind": kind,
        "id": number,
        "at": at.isoformat() if at else None,
        **fields,
    }


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class _Projects:
    """Which project something belongs to, looked up once."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._names = {pk(project): project.name for project in session.exec(select(Project))}
        self._teams = {pk(team): team for team in session.exec(select(Team))}

    def name(self, project_id: int | None) -> str | None:
        return self._names.get(project_id) if project_id is not None else None

    def team(self, team_id: int) -> str:
        team = self._teams.get(team_id)
        return team.name if team else ""

    def of_team(self, team_id: int | None) -> str | None:
        team = self._teams.get(team_id) if team_id is not None else None
        return self.name(team.project_id) if team else None

    def of_question(self, subject: Question) -> str | None:
        if subject.task_id is not None:
            task = self._session.get(Task, subject.task_id)
            return self.name(task.project_id) if task else None
        if subject.brief_id is not None:
            brief = self._session.get(Brief, subject.brief_id)
            return self.of_team(brief.team_id) if brief else None
        return None
