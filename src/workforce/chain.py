"""The chain of command: questions go up one step at a time; answers come back down.

Who the next step is follows the asker's team's list (see ``asking``); agents on no team
go to their superior, as always."""

from collections.abc import Callable

from sqlmodel import Session, col, select

from workforce import asking
from workforce.board.service import Board
from workforce.labels import OWNER as OWNER
from workforce.labels import agent_label
from workforce.models import (
    Agent,
    AgentKind,
    Brief,
    Directive,
    PlanStatus,
    Question,
    QuestionStatus,
    Role,
    TaskStatus,
    Team,
    utcnow,
)
from workforce.people import id_or_none, owner_of

_MAX_NOTE_CHARS = 300


class ChainOfCommand:
    def __init__(self, session: Session) -> None:
        self._session = session

    def captain(self, person_id: int | None = None) -> Agent | None:
        """A person's Captain. With nobody named, the host's."""
        whose = (
            col(Agent.person_id).is_(None) if person_id is None else Agent.person_id == person_id
        )
        return self._session.exec(
            select(Agent).where(Agent.kind == AgentKind.CAPTAIN, whose)
        ).first()

    def lead_of(self, team_id: int) -> Agent | None:
        query = select(Agent).where(Agent.team_id == team_id, Agent.kind == AgentKind.LEAD)
        return self._session.exec(query).first()

    def superior_of(self, agent: Agent) -> Agent | None:
        """Who this agent reports to. ``None`` means the owner."""
        if agent.kind is AgentKind.CAPTAIN:
            return None
        if agent.kind is AgentKind.WORKER and agent.team_id is not None:
            lead = self.lead_of(agent.team_id)
            if lead is not None:
                return lead
        # Up to the Captain of whoever this agent belongs to; the host's if they have none.
        whose = agent.person_id
        if agent.team_id is not None:
            team = self._session.get(Team, agent.team_id)
            whose = team.person_id if team else None
        return self.captain(whose) or self.captain()

    def ask(
        self,
        asker: Agent,
        text: str,
        *,
        task_id: int | None = None,
        brief_id: int | None = None,
        directive_id: int | None = None,
    ) -> Question:
        """Send a question about a task, brief or directive to the asker's superior."""
        question = self._new(asker, text)
        question.task_id, question.brief_id, question.directive_id = task_id, brief_id, directive_id
        return self._save(question)

    def escalate(self, question: Question, note: str = "") -> Question:
        """The recipient cannot answer, so the question goes up one more level.

        The question is passed on word for word. The recipient may attach one short
        note, clearly marked as theirs, but can never rewrite what was asked.
        """
        assert question.recipient_id is not None, "The owner has no one to escalate to"
        recipient = self._session.get_one(Agent, question.recipient_id)
        question.status = QuestionStatus.ESCALATED
        self._session.add(question)
        text = question.text
        if note:
            label = agent_label(self._session, recipient.id)
            text += f"\n\n[Note added by {label}: {note[:_MAX_NOTE_CHARS]}]"
        # The next step on the first asker's list after whoever is passing it on.
        first = self.subject_of(question)
        steps = self.steps_for(self._session.get_one(Agent, first.asker_id), first.text)
        if steps is not None and recipient in steps:
            later = steps[steps.index(recipient) + 1 :]
            after = later[0] if later else None
        else:
            after = self.superior_of(recipient)
        assert recipient.id is not None
        escalation = Question(
            asker_id=recipient.id, recipient_id=after.id if after else None, text=text
        )
        escalation.parent_id = question.id
        return self._save(escalation)

    def steps_for(
        self, asker: Agent, text: str, kinds: set[str] | None = None
    ) -> list[Agent | None] | None:
        """Who a question from ``asker`` goes to, in order, ending with the owner (None).
        None if the asker is on no team, and so has no team's list to follow. ``kinds``,
        if given, stands for the question's kinds instead of reading them from ``text``."""
        if asker.team_id is None:
            return None
        team = self._session.get(Team, asker.team_id)
        if team is None:
            return None
        kinds = kinds if kinds is not None else asking.kinds_of(text)
        found: list[Agent | None] = []
        for row in asking.team_path(self._session, team):
            if row["kind"] == asking.YOU:
                found.append(None)
                break
            if not row.get("on", True) or not asking.may_answer(row, kinds):
                continue
            who: Agent | None
            if row["kind"] == asking.LEAD:
                who = self.lead_of(team.id or 0)
            elif row["kind"] == asking.CAPTAIN:
                who = self.captain(team.person_id) or self.captain()
            else:
                who = self._someone_with(row["role"], team, asker)
            if who is not None and who.id != asker.id and who not in found:
                found.append(who)
        if not found or found[-1] is not None:
            found.append(None)
        return found

    def _someone_with(self, role: str, team: Team, asker: Agent) -> Agent | None:
        """Someone with the role in the asker's own workspace: on the asker's team if
        possible. Never the asker, and never anyone from another workspace, who would see
        work that is not theirs and leave its answer to the wrong owner."""
        found = [
            agent
            for agent in self._session.exec(
                select(Agent)
                .join(Role, col(Role.id) == col(Agent.role_id))
                .where(Role.name == role)
                .order_by(col(Agent.id))
            )
            if agent.id != asker.id and id_or_none(owner_of(self._session, agent)) == team.person_id
        ]
        on_team = [agent for agent in found if agent.team_id == team.id]
        chosen = on_team or found
        return chosen[0] if chosen else None

    def withdraw_for_task(self, task_id: int, *, reason: str) -> int:
        """Close every unanswered question about a task, at every level it reached."""
        return self._withdraw(lambda subject: subject.task_id == task_id, reason)

    def withdraw_for_directive(self, directive_id: int, *, reason: str) -> int:
        """Close every unanswered question about one of the owner's requests."""
        return self._withdraw(lambda subject: subject.directive_id == directive_id, reason)

    def _withdraw(self, concerns: Callable[[Question], bool], reason: str) -> int:
        pending = [
            question
            for question in self._session.exec(
                select(Question).where(col(Question.status) != QuestionStatus.ANSWERED)
            )
            if concerns(self.subject_of(question))
        ]
        for question in pending:
            question.status = QuestionStatus.ANSWERED
            question.answer = reason
            question.answered_by = OWNER
            question.answered_at = utcnow()
            self._session.add(question)
        return len(pending)

    def about(self, question: Question) -> str:
        """A short description of what a question concerns, for people reading it."""
        subject = self.subject_of(question)
        if subject.task_id is not None:
            task = Board(self._session).get_task(subject.task_id)
            return f"task #{task.id}: {task.title}"
        if subject.brief_id is not None:
            return f"brief #{subject.brief_id}"
        if subject.directive_id is not None:
            return f"your request #{subject.directive_id}"
        return "no specific item"

    def answer(self, question_id: int, text: str, *, answered_by: str) -> None:
        """Record an answer and relay it down to whoever first asked."""
        question = self._session.get_one(Question, question_id)
        if question.status is QuestionStatus.ANSWERED:
            raise ValueError(f"Question {question_id} is already answered")
        question.status = QuestionStatus.ANSWERED
        question.answer = text
        question.answered_by = answered_by
        question.answered_at = utcnow()
        self._session.add(question)
        if question.parent_id is not None:
            self.answer(question.parent_id, text, answered_by=answered_by)
        else:
            self._release_subject(question)

    def open_for_owner(self) -> list[Question]:
        return self._open(col(Question.recipient_id).is_(None))

    def open_for_agents(self) -> list[Question]:
        return self._open(col(Question.recipient_id).is_not(None))

    def subject_of(self, question: Question) -> Question:
        """The original question at the bottom of an escalation chain."""
        while question.parent_id is not None:
            question = self._session.get_one(Question, question.parent_id)
        return question

    def tip_of(self, question: Question) -> Question:
        """The highest level a question has reached so far."""
        while True:
            passed_up = self._session.exec(
                select(Question).where(Question.parent_id == question.id)
            ).first()
            if passed_up is None:
                return question
            question = passed_up

    def clarifications(
        self,
        *,
        task_id: int | None = None,
        brief_id: int | None = None,
        directive_id: int | None = None,
    ) -> list[tuple[str, str]]:
        """Answered (question, answer) pairs about one subject, oldest first."""
        query = select(Question).where(Question.status == QuestionStatus.ANSWERED)
        if task_id is not None:
            query = query.where(Question.task_id == task_id)
        elif brief_id is not None:
            query = query.where(Question.brief_id == brief_id)
        else:
            query = query.where(Question.directive_id == directive_id)
        rows = self._session.exec(query.order_by(col(Question.id)))
        return [(row.text, f"{row.answer} [from {row.answered_by}]") for row in rows]

    def _new(self, asker: Agent, text: str) -> Question:
        assert asker.id is not None
        steps = self.steps_for(asker, text)
        superior = steps[0] if steps is not None else self.superior_of(asker)
        return Question(
            asker_id=asker.id, recipient_id=superior.id if superior else None, text=text
        )

    def _save(self, question: Question) -> Question:
        self._session.add(question)
        self._session.flush()
        return question

    def _open(self, condition: object) -> list[Question]:
        query = (
            select(Question)
            .where(Question.status == QuestionStatus.OPEN)
            .where(condition)  # type: ignore[arg-type]
            .order_by(col(Question.id))
        )
        return list(self._session.exec(query))

    def _release_subject(self, question: Question) -> None:
        """The original asker has its answer, so its work can resume."""
        if question.task_id is not None:
            board = Board(self._session)
            if board.get_task(question.task_id).status is TaskStatus.BLOCKED:
                board.transition(
                    question.task_id,
                    TaskStatus.READY,
                    actor=question.answered_by,
                    detail="Question answered",
                )
        elif question.brief_id is not None:
            brief = self._session.get_one(Brief, question.brief_id)
            brief.status = PlanStatus.OPEN
            self._session.add(brief)
        elif question.directive_id is not None:
            directive = self._session.get_one(Directive, question.directive_id)
            directive.status = PlanStatus.OPEN
            self._session.add(directive)
