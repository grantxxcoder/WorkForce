"""The people who have agents in this office, and which agents are whose.

There is always a host: the owner of the machine. Everything that existed before there
were people is the host's. Anyone else is added by the host, signs in with a password of
their own, and owns the teams and the Captain that name them.
"""

import hashlib
import hmac
import secrets
from typing import Any

from sqlmodel import Session, col, select

from workforce.board.service import BoardError, NotFoundError
from workforce.config import get_settings
from workforce.models import Agent, Person, Team, pk

_ROUNDS = 200_000
_MIN_PASSWORD = 8


def host(session: Session, name: str = "") -> Person:
    """The host, made the first time he is asked for. ``name`` is what to call him then."""
    found = session.exec(select(Person).where(col(Person.host).is_(True))).first()
    if found is None:
        found = Person(name=name or get_settings().owner_name or "Host", host=True, rank=100)
        session.add(found)
        session.flush()
    return found


def everyone(session: Session) -> list[Person]:
    """The host and the people he added. Not his other workspaces (see ``workspaces``)."""
    host(session)
    return list(
        session.exec(
            select(Person)
            .where(col(Person.workspace).is_(False))
            .order_by(col(Person.host).desc(), col(Person.id))
        )
    )


def owners(session: Session) -> list[Person]:
    """Everyone who can own teams and agents: the host, people, and the host's workspaces."""
    host(session)
    return list(session.exec(select(Person).order_by(col(Person.host).desc(), col(Person.id))))


def named(session: Session, name: str) -> Person:
    found = session.exec(select(Person).where(Person.name == name.strip())).first()
    if found is None:
        raise NotFoundError(f"There is nobody called {name!r}")
    return found


def add(session: Session, name: str, password: str = "", rank: int = 0) -> Person:
    """Add someone. Without a password they exist, and can own teams, but cannot sign in."""
    wanted = " ".join(name.split())
    if not wanted:
        raise BoardError("Please give the person a name.")
    host(session)  # the host exists before anyone he adds
    taken = {person.name.lower() for person in session.exec(select(Person))}
    if wanted.lower() in taken:
        raise BoardError(f"There is already someone called {wanted}.")
    person = Person(name=wanted, rank=rank)
    if password:
        person.password_hash = _hashed(_acceptable(password))
    session.add(person)
    session.flush()
    return person


def set_password(session: Session, person_id: int, password: str) -> Person:
    person = _one(session, person_id)
    if person.host:
        raise BoardError("The host's password is the office password, set in workforce.env.")
    person.password_hash = _hashed(_acceptable(password))
    session.add(person)
    return person


def set_rank(session: Session, person_id: int, rank: int) -> Person:
    person = _one(session, person_id)
    person.rank = rank
    session.add(person)
    return person


def remove(session: Session, person_id: int) -> Person:
    """Someone with teams or agents is not removed: say what happens to those first."""
    person = _one(session, person_id)
    if person.host:
        raise BoardError("The host cannot be removed.")
    theirs = session.exec(select(Team).where(Team.person_id == person.id)).all()
    agents = session.exec(select(Agent).where(Agent.person_id == person.id)).all()
    if theirs or agents:
        raise BoardError(
            f"{person.name} still has {len(theirs)} team(s) and {len(agents)} agent(s) of "
            "their own. Remove those first."
        )
    session.delete(person)
    return person


def signed_in(session: Session, password: str) -> Person | None:
    """Whoever this password belongs to, among the people who are not the host."""
    if not password:
        return None
    for person in session.exec(select(Person).where(col(Person.host).is_(False))):
        if person.password_hash and _matches(password, person.password_hash):
            return person
    return None


def owner_of(session: Session, agent: Agent) -> Person:
    """Whose agent this is: its team's person, or its own if it has no team."""
    person_id = agent.person_id
    if agent.team_id is not None:
        team = session.get(Team, agent.team_id)
        person_id = team.person_id if team else None
    found = session.get(Person, person_id) if person_id is not None else None
    return found or host(session)


def company_of(session: Session, person: Person) -> str:
    """The company someone is with. Unless they say otherwise, the host's."""
    return person.company or host(session).company or get_settings().company_name


def id_or_none(person: Person | None) -> int | None:
    """How ownership is recorded: a person's id, or None for the host."""
    return None if person is None or person.host else person.id


def owns_team(session: Session, person_id: int | None, team_id: int | None) -> bool:
    """Whether a team is this person's. ``person_id`` None is the host."""
    team = session.get(Team, team_id) if team_id is not None else None
    return team is not None and team.person_id == person_id


def owns_agent(session: Session, person_id: int | None, agent_id: int | None) -> bool:
    agent = session.get(Agent, agent_id) if agent_id is not None else None
    if agent is None:
        return False
    if agent.team_id is not None:
        return owns_team(session, person_id, agent.team_id)
    return agent.person_id == person_id


def listing(session: Session) -> list[dict[str, Any]]:
    """Everyone, with what they own. Never anything a password could be worked out from."""
    teams = list(session.exec(select(Team)))
    agents = list(session.exec(select(Agent)))
    team_owner = {pk(team): team.person_id for team in teams}
    rows = []
    for person in everyone(session):
        mine = None if person.host else person.id
        rows.append(
            {
                "id": person.id,
                "name": person.name,
                "host": person.host,
                "rank": person.rank,
                "company": company_of(session, person),
                "can_sign_in": person.host or bool(person.password_hash),
                "teams": sum(team.person_id == mine and not team.retired for team in teams),
                "agents": sum(
                    (team_owner.get(a.team_id) if a.team_id is not None else a.person_id) == mine
                    for a in agents
                ),
            }
        )
    return rows


def _one(session: Session, person_id: int) -> Person:
    person = session.get(Person, person_id)
    if person is None:
        raise NotFoundError(f"Person {person_id} does not exist")
    return person


def _acceptable(password: str) -> str:
    if len(password) < _MIN_PASSWORD:
        raise BoardError(f"A password needs at least {_MIN_PASSWORD} characters.")
    return password


def _hashed(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), _ROUNDS)
    return f"pbkdf2_sha256${_ROUNDS}${salt}${digest.hex()}"


def _matches(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        made = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    except ValueError:
        return False
    return hmac.compare_digest(made.hex(), digest)
