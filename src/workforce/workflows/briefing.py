"""Conversation: the Captain, or a Lead he addresses by name, talks with the owner.

The agent only talks and says what should happen next. Code carries it out: a request
becomes a directive or a brief, an answer goes to the question it settles.
"""

import logging
from datetime import timedelta
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import machine
from workforce.agents.prompts import chat_prompt
from workforce.agents.protocol import ChatReply
from workforce.board.service import BoardError
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import AgentKind, ChatMessage, ChatStatus, pk, utcnow
from workforce.owner import OwnerDesk
from workforce.status import status_report
from workforce.workflows.base import Actor, Job, Staff, load_actor
from workforce.workflows.designing import architect_of

log = logging.getLogger(__name__)
REMEMBERED = timedelta(hours=2)  # how far back a conversation is carried
_MOST_EXCHANGES = 8
_APOLOGY = "I'm sorry, I lost my thread there and could not reply. Could you say that again?"


class Briefing:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        captain = ChainOfCommand(session).captain()
        query = (
            select(ChatMessage)
            .where(ChatMessage.status == ChatStatus.OPEN)
            .order_by(col(ChatMessage.id))
        )
        architect = architect_of(session)
        jobs = []
        for chat in session.exec(query):
            if architect is not None and chat.agent_id == architect.id:
                continue  # a design conversation: see ``designing``
            speaker = chat.agent_id or (captain.id if captain else None)
            jobs.append(Job(f"chat:{chat.id}", speaker, partial(self.run, pk(chat)), urgent=True))
        return jobs

    def run(self, chat_id: int) -> None:
        """Never raises: a message that cannot be answered says so to the owner."""
        try:
            reply, status = self._reply(chat_id), ChatStatus.ANSWERED
        except Exception:
            log.exception("Chat message %s failed", chat_id)
            reply, status = _APOLOGY, ChatStatus.FAILED
        with session_scope(self._engine) as session:
            chat = session.get_one(ChatMessage, chat_id)
            chat.reply, chat.status = reply, status
            session.add(chat)

    def _reply(self, chat_id: int) -> str:
        with session_scope(self._engine) as session:
            chat = session.get_one(ChatMessage, chat_id)
            captain = ChainOfCommand(session).captain()
            speaker_id = chat.agent_id or (captain.id if captain else None)
            if speaker_id is None:
                raise RuntimeError("There is no Captain")
            actor = load_actor(session, speaker_id)
            inbox = OwnerDesk(session).inbox()
            waiting = [(pk(q), q.text) for q in inbox.questions]
            stuck = [(pk(t), t.title) for t in [*inbox.blocked, *inbox.awaiting_signoff]]
            prompt = chat_prompt(
                chat.text,
                status_report(session),
                owner=self._staff.deps.owner_name,
                is_captain=actor.agent.kind is AgentKind.CAPTAIN,
                earlier=_earlier(session, chat),
                waiting=waiting,
                stuck=stuck,
            )
        run = self._staff.consult(
            actor, prompt, ChatReply, about=f"chat:{chat_id}", model=self._staff.deps.chat_model
        )
        reply = run.require()
        with session_scope(self._engine) as session:
            problem = self._carry_out(session, actor, reply)
        return f"{reply.message}\n({problem})" if problem else reply.message

    @staticmethod
    def _carry_out(session: Session, actor: Actor, reply: ChatReply) -> str | None:
        """Do what was decided in conversation. Returns what went wrong, if anything."""
        desk = OwnerDesk(session)
        try:
            if reply.action == "request" and actor.agent.kind is AgentKind.CAPTAIN:
                desk.direct(reply.request.strip())
            elif reply.action == "request" and actor.team is not None:
                desk.brief_team(pk(actor.team), reply.request.strip())
            elif reply.action == "answer":
                desk.answer(reply.question_id, reply.answer.strip())
            elif reply.action == "cancel":
                desk.cancel(reply.task_id, "Dropped by the owner in conversation")
            elif reply.action == "machine":
                machine.set_share(session, _machine_words(reply))
        except (BoardError, ValueError) as exc:
            return f"That did not go through: {exc}"
        return None


def _machine_words(reply: ChatReply) -> str:
    """What he allowed, in the words ``machine.set_share`` reads. Exact amounts win."""
    exact = [
        f"{reply.machine_cores} cores" if reply.machine_cores else "",
        f"{reply.machine_memory_gb:g} GB" if reply.machine_memory_gb else "",
    ]
    return " ".join(part for part in exact if part) or f"{reply.machine_percent}%"


def _earlier(session: Session, chat: ChatMessage) -> list[tuple[str, str]]:
    """Recent exchanges with the same agent, oldest first, so a follow-up makes sense."""
    query = (
        select(ChatMessage)
        .where(col(ChatMessage.id) < chat.id, ChatMessage.status == ChatStatus.ANSWERED)
        .where(col(ChatMessage.created_at) >= utcnow() - REMEMBERED)
        .order_by(col(ChatMessage.id).desc())
        .limit(_MOST_EXCHANGES)
    )
    same = [c for c in session.exec(query) if c.agent_id == chat.agent_id]
    return [(c.text, c.reply) for c in reversed(same)]
