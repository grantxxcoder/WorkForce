"""An agent answers a question from someone who reports to it, or passes it up."""

import logging
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.agents.prompts import answer_prompt
from workforce.agents.protocol import parse_reply
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import Agent, Brief, Directive, Question, QuestionStatus, Task
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)


class Answering:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        return [
            Job(f"question:{question.id}", question.recipient_id, partial(self.run, question.id))
            for question in ChainOfCommand(session).open_for_agents()
            if question.id is not None
        ]

    def run(self, question_id: int) -> None:
        """Never raises: if the recipient cannot give a usable reply, the question goes up."""
        try:
            self._answer(question_id)
        except Exception as exc:
            log.exception("Answering question %s failed", question_id)
            with session_scope(self._engine) as session:
                question = session.get_one(Question, question_id)
                if question.status is QuestionStatus.OPEN:
                    self._pass_up(session, question, question.text, f"{type(exc).__name__}")

    def _answer(self, question_id: int) -> None:
        with session_scope(self._engine) as session:
            question = session.get_one(Question, question_id)
            if question.status is not QuestionStatus.OPEN or question.recipient_id is None:
                return
            chain = ChainOfCommand(session)
            actor = load_actor(session, question.recipient_id)
            asker = session.get_one(Agent, question.asker_id)
            subject = chain.subject_of(question)
            prompt = answer_prompt(
                asker=asker.name,
                question=question.text,
                context=_describe_subject(session, subject),
                clarifications=chain.clarifications(
                    task_id=subject.task_id,
                    brief_id=subject.brief_id,
                    directive_id=subject.directive_id,
                ),
            )

        outcome = self._staff.consult(actor, prompt)
        if not outcome.ok:
            raise RuntimeError(outcome.summary)
        reply = parse_reply(outcome.summary)

        with session_scope(self._engine) as session:
            question = session.get_one(Question, question_id)
            if reply.kind == "answer":
                ChainOfCommand(session).answer(
                    question_id, reply.text, answered_by=actor.agent.name
                )
            else:
                self._pass_up(session, question, reply.text, "escalated")

    def _pass_up(self, session: Session, question: Question, text: str, why: str) -> None:
        log.info("Question %s goes up a level (%s)", question.id, why)
        ChainOfCommand(session).escalate(question, text)


def _describe_subject(session: Session, subject: Question) -> str:
    parts: list[str] = []
    if subject.task_id is not None:
        task = session.get_one(Task, subject.task_id)
        parts.append(f"Task #{task.id}: {task.title}\n{task.description}".strip())
        if task.brief_id is not None:
            parts.append(f"Part of this brief:\n{session.get_one(Brief, task.brief_id).text}")
    if subject.brief_id is not None:
        parts.append(f"Brief:\n{session.get_one(Brief, subject.brief_id).text}")
    if subject.directive_id is not None:
        parts.append(
            f"The owner's request:\n{session.get_one(Directive, subject.directive_id).text}"
        )
    return "\n\n".join(parts)
