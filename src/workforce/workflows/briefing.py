"""The Captain answers the owner in conversation, from a status report and nothing else."""

import logging
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.agents.prompts import chat_prompt
from workforce.agents.protocol import ChatReply
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import ChatMessage, ChatStatus, pk
from workforce.status import status_report
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)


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
        return [
            Job(f"chat:{chat.id}", captain.id if captain else None, partial(self.run, pk(chat)))
            for chat in session.exec(query)
        ]

    def run(self, chat_id: int) -> None:
        """Never raises: a message that cannot be answered says so to the owner."""
        try:
            reply, status = self._reply(chat_id), ChatStatus.ANSWERED
        except Exception as exc:
            log.exception("Chat message %s failed", chat_id)
            reply, status = f"I could not reply ({type(exc).__name__}: {exc})", ChatStatus.FAILED
        with session_scope(self._engine) as session:
            chat = session.get_one(ChatMessage, chat_id)
            chat.reply, chat.status = reply, status
            session.add(chat)

    def _reply(self, chat_id: int) -> str:
        with session_scope(self._engine) as session:
            chat = session.get_one(ChatMessage, chat_id)
            captain = ChainOfCommand(session).captain()
            if captain is None:
                raise RuntimeError("There is no Captain")
            actor = load_actor(session, pk(captain))
            prompt = chat_prompt(chat.text, status_report(session))
        run = self._staff.consult(actor, prompt, ChatReply, about=f"chat:{chat_id}")
        return run.require().message
