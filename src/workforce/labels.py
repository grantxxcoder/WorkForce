"""How people are named wherever a human reads it: ``Atlas (Captain)``."""

from sqlmodel import Session

from workforce.models import Agent, Role

OWNER = "owner"


def format_label(agent: Agent, role: Role) -> str:
    return f"{agent.name} ({role.name})"


def agent_label(session: Session, agent_id: int | None) -> str:
    """The display label for an agent id; ``None`` is the owner."""
    if agent_id is None:
        return OWNER
    agent = session.get_one(Agent, agent_id)
    return format_label(agent, session.get_one(Role, agent.role_id))
