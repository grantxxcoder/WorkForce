"""Design conversation: the Architect thinks a whole project through with the owner.

The Architect reads the repository and the plans kept in it, and changes nothing. When
the owner says to go ahead with a plan, code hands it to the Captain as a request. It
runs on the largest model, so one conversation is capped; code keeps the count.
"""

import logging
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session, col, func, select

from workforce.agents.prompts import architect_prompt
from workforce.agents.protocol import ArchitectReply
from workforce.db import session_scope
from workforce.models import (
    Agent,
    AgentKind,
    ChatMessage,
    ChatStatus,
    Project,
    Setting,
    Transcript,
    pk,
    utcnow,
)
from workforce.owner import OwnerDesk
from workforce.status import status_report
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)
REMEMBERED = timedelta(hours=24)  # a design conversation is picked up again the next day
_MOST_EXCHANGES = 20
_SINCE = "architect_since"  # where the conversation in hand began
_PROJECT = "architect_project"  # the project last talked about
_ABOUT = "design:"
_APOLOGY = "I lost my thread there and could not reply. Could you say that again?"
_SMALLEST_TURN_USD = 0.25  # below this there is not enough left to read and answer


def architect_of(session: Session) -> Agent | None:
    return session.exec(select(Agent).where(Agent.kind == AgentKind.ARCHITECT)).first()


def start_afresh(session: Session) -> None:
    """Begin a new conversation: earlier exchanges are left out, and the cap starts again."""
    session.merge(Setting(key=_SINCE, value=utcnow().isoformat()))


def began(session: Session) -> datetime:
    """When the conversation in hand began: where he last started afresh, else a day ago."""
    floor = utcnow() - REMEMBERED
    marked = session.get(Setting, _SINCE)
    return max(floor, datetime.fromisoformat(marked.value)) if marked else floor


def spent(session: Session) -> float:
    """What the conversation in hand has cost so far."""
    total = session.exec(
        select(func.coalesce(func.sum(Transcript.cost_usd), 0.0)).where(
            col(Transcript.about).startswith(_ABOUT), Transcript.created_at >= began(session)
        )
    ).one()
    return float(total)


class Designing:
    def __init__(self, engine: Engine, staff: Staff, *, cap_usd: float = 5.0) -> None:
        self._engine, self._staff, self._cap = engine, staff, cap_usd

    def pending(self, session: Session) -> list[Job]:
        architect = architect_of(session)
        if architect is None:
            return []
        waiting = select(ChatMessage).where(
            ChatMessage.status == ChatStatus.OPEN, ChatMessage.agent_id == architect.id
        )
        # Each conversation runs on, and is paid by, the workspace it is held in.
        return [
            Job(
                f"design:{chat.id}",
                architect.id,
                partial(self.run, pk(chat)),
                urgent=True,
                workspace=chat.person_id,
            )
            for chat in session.exec(waiting.order_by(col(ChatMessage.id)))
        ]

    def run(self, chat_id: int) -> None:
        """Never raises: a message that cannot be answered says so to the owner."""
        try:
            reply, status = self._reply(chat_id), ChatStatus.ANSWERED
        except Exception:
            log.exception("Design message %s failed", chat_id)
            reply, status = _APOLOGY, ChatStatus.FAILED
        with session_scope(self._engine) as session:
            chat = session.get_one(ChatMessage, chat_id)
            chat.reply, chat.status = reply, status
            session.add(chat)

    def _reply(self, chat_id: int) -> str:
        with session_scope(self._engine) as session:
            chat = session.get_one(ChatMessage, chat_id)
            whose = chat.person_id  # the workspace the conversation is held in pays for it
            left = self._cap - spent(session)
            if left < _SMALLEST_TURN_USD:
                return (
                    f"This conversation has reached its limit of ${self._cap:.2f}, so I have "
                    "not read or thought about that. Say /architect new to start a fresh "
                    "one, or raise WORKFORCE_ARCHITECT_CAP_USD."
                )
            project = _project_for(session, chat.text)
            if project is None:
                return "There is no project for me to look at yet. Add one to the seed file."
            architect = architect_of(session)
            if architect is None:
                raise RuntimeError("There is no Architect")
            actor = replace(load_actor(session, pk(architect)), project=project)
            prompt = architect_prompt(
                chat.text,
                status_report(session, chat.person_id),
                project=project.name,
                owner=self._staff.deps.owner_name,
                earlier=_earlier(session, chat),
                protected=(*project.protected, *project.owner_only),
            )
        run = self._staff.consult(
            actor,
            prompt,
            ArchitectReply,
            about=f"{_ABOUT}{chat_id}",
            budget_usd=min(actor.role.task_budget_usd, left),
            charge_to=whose,
        )
        reply = run.require()
        if reply.action == "handoff":
            with session_scope(self._engine) as session:
                # To the Captain of the workspace the conversation was in.
                whose = session.get_one(ChatMessage, chat_id).person_id
                request = OwnerDesk(session, whose).direct(reply.plan.strip())
                return f"{reply.message}\n(Handed to the Captain as request {request.id}.)"
        return reply.message


def _project_for(session: Session, text: str) -> Project | None:
    """The project he means: one he names, else the one last talked about, else the first."""
    projects = list(session.exec(select(Project).order_by(col(Project.id))))
    said = text.lower()
    named = next((p for p in projects if p.name.lower() in said), None)
    if named is not None:
        session.merge(Setting(key=_PROJECT, value=named.name))
        return named
    last = session.get(Setting, _PROJECT)
    remembered = next((p for p in projects if last and p.name == last.value), None)
    return remembered or (projects[0] if projects else None)


def _earlier(session: Session, chat: ChatMessage) -> list[tuple[str, str]]:
    """This conversation so far, oldest first."""
    query = (
        select(ChatMessage)
        .where(col(ChatMessage.id) < chat.id, ChatMessage.status == ChatStatus.ANSWERED)
        .where(ChatMessage.agent_id == chat.agent_id)
        .where(col(ChatMessage.created_at) >= began(session))
        .order_by(col(ChatMessage.id).desc())
        .limit(_MOST_EXCHANGES)
    )
    return [(c.text, c.reply) for c in reversed(list(session.exec(query)))]
