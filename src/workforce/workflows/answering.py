"""An agent answers a question from someone who reports to it, or passes it up."""

import logging
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.agents.prompts import answer_prompt, package_prompt
from workforce.agents.protocol import Answer, PackageDecision
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.labels import agent_label
from workforce.models import AgentKind, Brief, Directive, Question, QuestionStatus, Task
from workforce.packages import service as packages
from workforce.workflows.base import Actor, Job, Staff, load_actor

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
                    self._pass_up(session, question, "", f"{type(exc).__name__}")

    def _answer(self, question_id: int) -> None:
        with session_scope(self._engine) as session:
            question = session.get_one(Question, question_id)
            if question.status is not QuestionStatus.OPEN or question.recipient_id is None:
                return
            chain = ChainOfCommand(session)
            actor = load_actor(session, question.recipient_id)
            subject = chain.subject_of(question)
            wanted = packages.pending_for(session, question)
            if wanted is not None and actor.agent.kind not in (AgentKind.LEAD, AgentKind.CAPTAIN):
                # Adding a package is a Lead's or the Captain's decision, whoever a team's
                # question list sends it to first: it goes on to the next one, unread.
                self._pass_up(session, question, "", "a package is not mine to decide")
                return
            if wanted is not None:
                package_ask = package_prompt(
                    asker=agent_label(session, question.asker_id),
                    request=question.text,
                    facts=wanted.facts,
                    context=_describe_subject(session, subject),
                    is_captain=actor.agent.kind is AgentKind.CAPTAIN,
                    searchable=True,
                )
            prompt = answer_prompt(
                asker=agent_label(session, question.asker_id),
                question=question.text,
                context=_describe_subject(session, subject),
                clarifications=chain.clarifications(
                    task_id=subject.task_id,
                    brief_id=subject.brief_id,
                    directive_id=subject.directive_id,
                ),
            )

        if wanted is not None:
            self._decide_on_package(question_id, actor, package_ask)
            return
        reply = self._staff.consult(
            actor, prompt, Answer, about=f"question:{question_id}"
        ).require()

        with session_scope(self._engine) as session:
            question = session.get_one(Question, question_id)
            if reply.decision == "answer":
                ChainOfCommand(session).answer(question_id, reply.answer, answered_by=actor.label)
            else:
                self._pass_up(session, question, reply.note, "escalated")

    def _decide_on_package(self, question_id: int, actor: Actor, prompt: str) -> None:
        """Approve, refuse or pass up a package request. Facts first; the web if in doubt."""
        reply = self._staff.consult(
            actor, prompt, PackageDecision, about=f"question:{question_id}", web_search=True
        ).require()
        with session_scope(self._engine) as session:
            question = session.get_one(Question, question_id)
            wanted = packages.pending_for(session, question)
            if wanted is None or question.status is not QuestionStatus.OPEN:
                return  # settled another way while this agent was thinking
            is_lead = actor.agent.kind is not AgentKind.CAPTAIN
            if reply.decision == "approve" and is_lead and "WARNING" in wanted.facts:
                # A rule, not a judgement: a Lead never approves past a warning.
                note = f"I would approve it, but the facts carry a warning. {reply.note}"
                self._pass_up(session, question, note, "warning")
            elif reply.decision == "approve":
                try:
                    packages.approve(session, wanted, decided_by=actor.label, note=reply.note)
                except packages.PackageError as exc:
                    self._pass_up(session, question, f"I approve it, but {exc}.", "no way to add")
            elif reply.decision == "reject":
                packages.reject(session, wanted, decided_by=actor.label, note=reply.note)
            else:
                self._pass_up(session, question, reply.note, "escalated")

    def _pass_up(self, session: Session, question: Question, note: str, why: str) -> None:
        log.info("Question %s goes up a level (%s)", question.id, why)
        ChainOfCommand(session).escalate(question, note)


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
