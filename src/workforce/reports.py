"""Short reports for the owner: what changed on a task and what to check himself."""

from sqlmodel import Session

from workforce.board.service import Board
from workforce.models import Task, pk
from workforce.owner import OwnerDesk

NOTHING_TO_CHECK = "QA listed nothing for you to check."


def task_report(session: Session, task: Task) -> str:
    """What a task changed and the steps QA suggests the owner tries himself."""
    checks = Board(session).checks(pk(task))
    lines = [f"Task {task.id}: {task.title} [{task.status.value}]"]
    if task.summary:
        lines.append(f"Changed: {task.summary}")
    if task.pr_url:
        lines.append(f"Pull request: {task.pr_url}")
    if checks:
        lines.append("To check yourself:")
        lines += [f"  {number}. {check}" for number, check in enumerate(checks, start=1)]
    else:
        lines.append(NOTHING_TO_CHECK)
    return "\n".join(lines)


def signoff_reports(session: Session, person_id: int | None = None) -> list[str]:
    """One report per task waiting for the owner's sign-off, oldest first."""
    return [
        task_report(session, task)
        for task in OwnerDesk(session, person_id).inbox().awaiting_signoff
    ]
