"""How people are named wherever a human reads it.

Only the Captain and the Leads have names: ``Atlas (Captain)``. Everyone else is known
by their role, numbered when a team has several of them: ``Software Engineer 2``. Each
agent still has a unique internal name, used for its memory, branches and the seed file.
"""

from sqlalchemy.orm import object_session
from sqlmodel import Session, col, select

from workforce.models import Agent, AgentKind, Role

OWNER = "owner"
NAMED = (AgentKind.CAPTAIN, AgentKind.LEAD, AgentKind.ARCHITECT)  # the ones he talks to


def shown_name(agent: Agent, role: Role) -> str:
    """What an agent is called: its name if it has one to show, otherwise its role."""
    if agent.kind in NAMED:
        return agent.name
    session = object_session(agent)
    if session is None or agent.team_id is None:
        return role.name
    alike = session.execute(
        select(Agent.id)
        .where(Agent.team_id == agent.team_id, Agent.role_id == agent.role_id)
        .where(col(Agent.kind).not_in(NAMED))
        .order_by(col(Agent.id))
    ).scalars()
    ids = list(alike)
    return role.name if len(ids) < 2 else f"{role.name} {ids.index(agent.id) + 1}"


def format_label(agent: Agent, role: Role) -> str:
    return f"{agent.name} ({role.name})" if agent.kind in NAMED else shown_name(agent, role)


def agent_label(session: Session, agent_id: int | None) -> str:
    """The display label for an agent id; ``None`` is the owner."""
    if agent_id is None:
        return OWNER
    agent = session.get_one(Agent, agent_id)
    return format_label(agent, session.get_one(Role, agent.role_id))


def agents_called(session: Session, text: str, team_id: int | None = None) -> list[Agent]:
    """Everyone the words could mean: by internal name, or by what they are called.

    ``team_id`` narrows it to one team, where "Software Engineer 2" means one person.
    """
    wanted = text.strip().lower()
    query = select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id))
    if team_id is not None:
        query = query.where(Agent.team_id == team_id)
    found = []
    for agent, role in session.exec(query.order_by(col(Agent.id))):
        if wanted in (agent.name.lower(), shown_name(agent, role).lower(), role.name.lower()):
            found.append(agent)
    exact = [agent for agent in found if agent.name.lower() == wanted]
    return exact or found


def one_agent(session: Session, text: str, team_id: int | None = None) -> Agent:
    """The single agent the words mean, or an error that says how to be clearer."""
    from workforce.board.service import BoardError  # the board imports this module

    found = agents_called(session, text, team_id)
    if not found and team_id is not None:
        found = agents_called(session, text)
    if not found:
        raise BoardError(f"There is nobody called {text.strip()!r}")
    if len(found) > 1:
        options = ", ".join(
            sorted({format_label(a, session.get_one(Role, a.role_id)) for a in found})
        )
        raise BoardError(
            f"{text.strip()!r} could be several people ({options}). Say which, with the "
            "number or the agent's own name from the seed file."
        )
    return found[0]
