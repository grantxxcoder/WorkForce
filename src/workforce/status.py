"""A plain-text picture of the workforce right now, built from the database alone."""

from sqlmodel import Session, col, select

from workforce import stop
from workforce.chain import ChainOfCommand
from workforce.labels import agent_label, format_label
from workforce.models import Agent, Project, Role, Task, TaskStatus
from workforce.owner import OwnerDesk
from workforce.teams import active_teams

_ACTIVE = [
    TaskStatus.IN_PROGRESS,
    TaskStatus.IN_QA,
    TaskStatus.IN_LEAD_REVIEW,
    TaskStatus.IN_STEP,
    TaskStatus.AWAITING_SIGNOFF,
    TaskStatus.BLOCKED,
    TaskStatus.READY,
    TaskStatus.BACKLOG,
]


def status_report(session: Session, person_id: int | None = None) -> str:
    """One workspace's teams, who is on them, every unfinished task, and what is waiting
    on the owner. With nobody named, the host's own."""
    lines: list[str] = []
    halted = stop.stopped(session)
    if halted:
        lines.append(f"STOPPED. {stop.describe(halted)} /go starts everything again.\n")
    chain = ChainOfCommand(session)
    captain = chain.captain(person_id)
    if captain is not None:
        lines.append(f"Captain: {agent_label(session, captain.id)}")
    for team in active_teams(session):
        if team.person_id != person_id:
            continue
        project = session.get_one(Project, team.project_id)
        state = " [PAUSED]" if team.paused else ""
        lines.append(f"\nTeam {team.name}{state} ({team.type.value}, project {project.name})")
        members = session.exec(
            select(Agent, Role)
            .join(Role, col(Role.id) == col(Agent.role_id))
            .where(Agent.team_id == team.id)
            .order_by(col(Agent.id))
        )
        lines.append("  Members: " + ", ".join(format_label(a, r) for a, r in members))
        tasks = list(
            session.exec(
                select(Task)
                .where(Task.team_id == team.id, col(Task.status).in_(_ACTIVE))
                .order_by(col(Task.id))
            )
        )
        if not tasks:
            lines.append("  No unfinished tasks.")
        for task in tasks:
            who = agent_label(session, task.assignee_id) if task.assignee_id else "unassigned"
            lines.append(f"  #{task.id} [{task.status.value}] {task.title} ({who})")

    inbox = OwnerDesk(session, person_id).inbox()
    waiting = (
        len(inbox.questions)
        + len(inbox.awaiting_signoff)
        + len(inbox.blocked)
        + len(inbox.failed_directives)
        + len(inbox.failed_briefs)
        + len(inbox.plans_waiting)
    )
    lines.append(f"\nWaiting on the owner: {waiting} item(s).")
    return "\n".join(lines).strip()
