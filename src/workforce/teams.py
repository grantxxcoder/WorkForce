"""Retiring a team: it gets no more work and leaves the office, and its history stays.

Nothing is deleted, so the record of who did what remains complete and a retired team
can be brought back.
"""

from sqlmodel import Session, col, select

from workforce.board.service import Board, BoardError, NotFoundError
from workforce.chain import OWNER, ChainOfCommand
from workforce.models import Activity, Agent, Task, TaskStatus, Team, pk

_FINISHED = (TaskStatus.DONE, TaskStatus.CANCELLED)


def active_teams(session: Session) -> list[Team]:
    """Every team that has not been retired, oldest first."""
    query = select(Team).where(col(Team.retired).is_(False)).order_by(col(Team.id))
    return list(session.exec(query))


def retired_team_ids(session: Session) -> set[int]:
    retired = session.exec(select(Team).where(col(Team.retired).is_(True)))
    return {pk(team) for team in retired}


def team_named(session: Session, name: str) -> Team:
    team = session.exec(select(Team).where(col(Team.name).ilike(name.strip()))).first()
    if team is None:
        known = ", ".join(team.name for team in session.exec(select(Team).order_by(col(Team.id))))
        raise NotFoundError(f"There is no team called {name.strip()!r}. Teams: {known}")
    return team


def retire(session: Session, name: str) -> tuple[Team, int]:
    """Retire a team. Returns it and how many unfinished tasks were cancelled."""
    team = team_named(session, name)
    if team.retired:
        raise BoardError(f"{team.name} is already retired")
    members = select(Agent.id).where(Agent.team_id == team.id)
    if session.exec(select(Activity).where(col(Activity.agent_id).in_(members))).first():
        raise BoardError(
            f"Someone on {team.name} is working right now. Pause the team, wait for the "
            "job to finish, then retire it."
        )
    board, chain = Board(session), ChainOfCommand(session)
    unfinished = session.exec(
        select(Task).where(Task.team_id == team.id, col(Task.status).not_in(_FINISHED))
    ).all()
    for task in unfinished:
        board.transition(pk(task), TaskStatus.CANCELLED, actor=OWNER, detail="Team retired")
        chain.withdraw_for_task(pk(task), reason="Team retired")
    team.retired = True
    session.add(team)
    return team, len(unfinished)


def restore(session: Session, name: str) -> Team:
    """Bring a retired team back, as it was."""
    team = team_named(session, name)
    if not team.retired:
        raise BoardError(f"{team.name} is not retired")
    team.retired = False
    session.add(team)
    return team
