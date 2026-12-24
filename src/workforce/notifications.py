"""Turns things that need the owner into messages, and decides when they may be sent."""

from datetime import datetime, time
from zlib import crc32
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from workforce import asking, people, stop, workspaces
from workforce.chain import ChainOfCommand
from workforce.labels import agent_label
from workforce.models import (
    Agent,
    ChatMessage,
    ChatStatus,
    Incident,
    Notification,
    NotificationStatus,
    PackageStatus,
    Question,
    Task,
    Team,
    utcnow,
)
from workforce.owner import OwnerDesk
from workforce.packages import service as packages
from workforce.reports import task_report
from workforce.training import admin

NEEDS_OWNER = "needs you"  # how a training report marks what only the owner can settle


class Notifier:
    def __init__(
        self,
        session: Session,
        *,
        notify_from: time,
        notify_until: time,
        timezone: str,
        owner: str = "",
        person_id: int | None = None,
    ) -> None:
        """One workspace's messages: ``person_id`` None is the main one."""
        self._session = session
        self._person = person_id
        self._hey = f"{owner}, " if owner else ""  # how a message to him opens
        self._from = notify_from
        self._until = notify_until
        self._zone = ZoneInfo(timezone)

    def collect(self) -> int:
        """Queue a notification for everything new that needs the owner. Returns how many."""
        inbox = OwnerDesk(self._session, self._person).inbox()
        chain = ChainOfCommand(self._session)
        created = 0
        for question in inbox.questions:
            asker = agent_label(self._session, question.asker_id)
            wanted = packages.pending_for(self._session, question)
            how = "Just reply to this message with your answer."
            if wanted is not None:
                how = (
                    f"Reply to this message to talk through another way, or decide it: "
                    f"/package approve {wanted.id} or /package reject {wanted.id} <reason>"
                )
            reach = self._reach(chain, question)
            self._settle_pending(question, reach)
            if reach == "inbox":
                continue  # the team's list says: only in the office's Notifications
            created += self._queue(
                f"question:{question.id}",
                f"{self._hey}{asker} needs a decision from you about {chain.about(question)} "
                f"(question {question.id}):\n\n{question.text}\n\n{how}",
                question_id=question.id,
                urgent=reach == "urgent",
            )
        for request in packages.unfinished(self._session):
            task = self._session.get(Task, request.task_id)
            if task is None or not people.owns_team(self._session, self._person, task.team_id):
                continue
            if request.status is PackageStatus.FAILED:
                created += self._queue(
                    f"package-failed:{request.id}:{crc32(request.note.encode())}",
                    f"{self._hey}the package {packages.spec(request)} was merged, but it would "
                    f"not install for the checks, so the task that needs it is waiting.\n"
                    f"{request.note}\n\n/package retry {request.id} to try again",
                )
        for task in inbox.awaiting_signoff:
            created += self._queue(
                f"signoff:{task.id}:{task.review_rounds}:{task.updated_at.isoformat()}",
                f"{self._hey}this one is ready for you to look over.\n\n"
                f"{task_report(self._session, task)}\n\n"
                f"/approve {task.id} to merge it, or /reject {task.id} <what to change>",
            )
        for task in inbox.blocked:
            created += self._queue(
                f"blocked:{task.id}:{task.updated_at.isoformat()}",
                f"{self._hey}task {task.id} ({task.title}) has stopped and needs you to decide "
                f"what happens next.\n{task.blocked_reason}\n\n"
                f"/retry {task.id} or /cancel {task.id}",
            )
        for directive in inbox.failed_directives:
            created += self._queue(
                f"failed-directive:{directive.id}",
                f"{self._hey}I could not turn your request into a plan: {directive.text}\n"
                f"{directive.detail}\n\n/replan {directive.id} to try again",
            )
        for brief in inbox.failed_briefs:
            created += self._queue(
                f"failed-brief:{brief.id}",
                f"{self._hey}a brief could not be planned (brief {brief.id}): {brief.text}\n"
                f"{brief.detail}",
            )
        # Training is shared by every workspace, so it is told in the main one.
        incidents: list[Incident] = (
            []
            if self._person is not None
            else list(self._session.exec(select(Incident).order_by(col(Incident.id))))
        )
        for incident in incidents:
            # Training that sorted itself out waits for the morning brief. Only training
            # that is stuck without him is worth a message.
            if admin.settled(self._session, incident):
                report = admin.incident_report(self._session, incident)
                if NEEDS_OWNER in report:
                    created += self._queue(
                        f"training:{incident.id}:{crc32(report.encode())}",
                        f"{self._hey}training has got stuck and needs a word from you.\n{report}",
                    )
        for chat in self._session.exec(
            select(ChatMessage).where(
                col(ChatMessage.status) != ChatStatus.OPEN, ChatMessage.person_id == self._person
            )
        ):
            speaker = (
                self._session.get(Agent, chat.agent_id)
                if chat.agent_id
                else chain.captain(self._person)
            )
            name = speaker.name if speaker else "Captain"
            created += self._queue(f"chat:{chat.id}", f"{name}: {chat.reply}", urgent=True)
        halted = stop.stopped(self._session)
        if halted and self._person is None:  # one switch for all: told once, in the main one
            created += self._queue(
                f"stopped:{halted.get('since', '')}",
                f"{self._hey}{stop.describe(halted)} Nothing new starts in any workspace. "
                "/go starts everything again.",
                urgent=True,
            )
        workspace = workspaces.get(self._session, self._person)
        why = workspaces.held(self._session, workspace)
        if why:
            day = utcnow().date().isoformat()
            created += self._queue(
                f"held:{self._person}:{day}:{crc32(why.encode())}",
                f"{self._hey}{workspaces.shown_name(self._session, workspace)} has stopped "
                f"starting new work: {why}. Work already running finishes. "
                + (
                    "Add the key to workforce.env and run docker compose up -d."
                    if not workspaces.key_present(workspace)
                    else "Raise the cap in the office (Actions, Workspaces), or it starts "
                    "again when the day or month turns over."
                ),
            )
        return created

    def _settle_pending(self, question: Question, reach: str) -> None:
        """A message about a question not sent yet follows how the owner wants to hear
        now: dropped for "only in Notifications", sent at once for "urgent"."""
        pending = self._session.exec(
            select(Notification).where(
                Notification.question_id == question.id,
                Notification.status == NotificationStatus.PENDING,
            )
        ).all()
        for note in pending:
            if reach == "inbox":
                self._session.delete(note)
            elif note.urgent != (reach == "urgent"):
                note.urgent = reach == "urgent"
                self._session.add(note)

    def _reach(self, chain: ChainOfCommand, question: Question) -> str:
        """How the owner is reached about a question: as its first asker's team says."""
        first = self._session.get(Agent, chain.subject_of(question).asker_id)
        team = self._session.get(Team, first.team_id) if first and first.team_id else None
        return asking.reach(asking.team_path(self._session, team)) if team else "message"

    def due(self, now: datetime | None = None) -> list[Notification]:
        """Pending notifications that may be sent at ``now``, oldest first."""
        query = (
            select(Notification)
            .where(Notification.status == NotificationStatus.PENDING)
            .where(Notification.person_id == self._person)
            .order_by(col(Notification.id))
        )
        if not self.within_hours(now or utcnow()):
            query = query.where(col(Notification.urgent).is_(True))
        return list(self._session.exec(query))

    def within_hours(self, now: datetime) -> bool:
        local = now.astimezone(self._zone).time()
        return self._from <= local < self._until

    def mark_sent(self, notification: Notification, message_id: int) -> None:
        notification.status = NotificationStatus.SENT
        notification.message_id = message_id
        notification.sent_at = utcnow()
        self._session.add(notification)

    def replying_to(self, message_id: int, person_id: int | None) -> tuple[int | None, int | None]:
        """The question a message announced, and whose workspace it came from. A message
        not sent by the bot keeps the workspace it was written in."""
        found = self._session.exec(
            select(Notification).where(Notification.message_id == message_id)
        ).first()
        if found is None:
            return None, person_id
        return found.question_id, found.person_id

    def question_for_message(self, message_id: int) -> int | None:
        """Which question a chat message announced, so a reply to it can answer it."""
        query = select(Notification.question_id).where(Notification.message_id == message_id)
        return self._session.exec(query).first()

    def _queue(
        self, key: str, text: str, *, urgent: bool = False, question_id: int | None = None
    ) -> int:
        exists = self._session.exec(
            select(Notification.id).where(Notification.dedupe_key == key)
        ).first()
        if exists is not None:
            return 0
        self._session.add(
            Notification(
                dedupe_key=key,
                text=text,
                urgent=urgent,
                question_id=question_id,
                person_id=self._person,
            )
        )
        self._session.flush()
        return 1
