"""Retiring a team: it gets no more work and leaves the office, and its history stays.

Nothing is deleted, so the record of who did what remains complete and a retired team
can be brought back.
"""

import re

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


MAX_NAME = 40
_RESERVED = ("atrium", "factory", "captain's office", "training room", "whole office")
_REMOVED = re.compile(r" \(removed(?: \d+)?\)$")


def key_of(team: Team) -> str:
    """What the seed file calls the team, whatever its room is called now."""
    return team.key or team.name


def team_keyed(session: Session, key: str) -> Team | None:
    for team in session.exec(select(Team).order_by(col(Team.id))):
        if key_of(team) == key:
            return team
    return None


def free_name(session: Session, name: str, *, for_team: int | None = None) -> str:
    """Check a room name can be used, and make way for it if a removed team still has it.

    Names are unique among the teams in the office. A removed team gives its name up:
    it is kept as "Name (removed)" and gets its name back on return if it is still free.
    """
    wanted = " ".join(name.split())
    if not wanted or len(wanted) > MAX_NAME:
        raise BoardError(f"A room name is between 1 and {MAX_NAME} characters")
    if ":" in wanted or wanted.startswith("/"):
        raise BoardError('A room name cannot contain ":" or start with "/"')
    if wanted.lower() in _RESERVED:
        raise BoardError(f"{wanted!r} is the name of a shared room")
    holder = session.exec(select(Team).where(col(Team.name).ilike(wanted))).first()
    if holder is None or holder.id == for_team:
        return wanted
    if not holder.retired:
        raise BoardError(f"There is already a room called {holder.name}")
    _set_aside(session, holder)
    return wanted


def _set_aside(session: Session, team: Team) -> None:
    taken = {name.lower() for name in session.exec(select(Team.name))}
    base, number = _REMOVED.sub("", team.name), 1
    aside = f"{base} (removed)"
    while aside.lower() in taken:
        number += 1
        aside = f"{base} (removed {number})"
    team.key = key_of(team)
    team.name = aside
    session.add(team)
    session.flush()


def rename(session: Session, team_id: int, name: str) -> Team:
    """Call a team's room something else. Its history, people and seed entry are untouched."""
    team = session.get(Team, team_id)
    if team is None:
        raise NotFoundError(f"Team {team_id} does not exist")
    new = free_name(session, name, for_team=team_id)
    team.key = key_of(team)  # fixed before the name moves away from it
    team.name = new
    session.add(team)
    session.flush()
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
    original = _REMOVED.sub("", team.name)
    if original != team.name:  # its name was given to another room while it was away
        taken = session.exec(select(Team).where(col(Team.name).ilike(original))).first()
        if taken is None:
            team.name = original
    session.add(team)
    return team
