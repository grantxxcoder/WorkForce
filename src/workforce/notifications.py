"""Turns things that need the owner into messages, and decides when they may be sent."""

from datetime import datetime, time
from zlib import crc32
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from workforce.chain import ChainOfCommand
from workforce.delivery.report import announcement
from workforce.labels import agent_label
from workforce.models import (
    ChatMessage,
    ChatStatus,
    Delivery,
    Incident,
    Notification,
    NotificationStatus,
    PackageStatus,
    utcnow,
)
from workforce.owner import OwnerDesk
from workforce.packages import service as packages
from workforce.reports import task_report
from workforce.training import admin


class Notifier:
    def __init__(
        self, session: Session, *, notify_from: time, notify_until: time, timezone: str
    ) -> None:
        self._session = session
        self._from = notify_from
        self._until = notify_until
        self._zone = ZoneInfo(timezone)

    def collect(self) -> int:
        """Queue a notification for everything new that needs the owner. Returns how many."""
        inbox = OwnerDesk(self._session).inbox()
        chain = ChainOfCommand(self._session)
        created = 0
        for question in inbox.questions:
            asker = agent_label(self._session, question.asker_id)
            wanted = packages.pending_for(self._session, question)
            how = "Reply to this message to answer."
            if wanted is not None:
                how = (
                    f"Reply to this message to talk through another way, or decide it: "
                    f"/package approve {wanted.id} or /package reject {wanted.id} <reason>"
                )
            created += self._queue(
                f"question:{question.id}",
                f"QUESTION {question.id} from {asker}, about {chain.about(question)}:\n\n"
                f"{question.text}\n\n{how}",
                question_id=question.id,
            )
        for delivery in self._session.exec(select(Delivery)):
            # A second attempt at the same brief is news too, so the outcome is in the key.
            key = f"delivery:{delivery.brief_id}:{delivery.created_at.isoformat()}"
            created += self._queue(key, announcement(delivery), urgent=True)
        for request in packages.unfinished(self._session):
            if request.status is PackageStatus.FAILED:
                created += self._queue(
                    f"package-failed:{request.id}:{crc32(request.note.encode())}",
                    f"PACKAGE NOT INSTALLED: {packages.spec(request)} is merged, but installing "
                    f"it for the checks failed.\n{request.note}\n\n"
                    f"/package retry {request.id} to try again",
                )
        for task in inbox.awaiting_signoff:
            created += self._queue(
                f"signoff:{task.id}:{task.review_rounds}:{task.updated_at.isoformat()}",
                f"READY FOR SIGN-OFF\n{task_report(self._session, task)}\n\n"
                f"/approve {task.id} to merge it, or /reject {task.id} <what to change>",
            )
        for task in inbox.blocked:
            created += self._queue(
                f"blocked:{task.id}:{task.updated_at.isoformat()}",
                f"BLOCKED: task {task.id}, {task.title}\n{task.blocked_reason}\n\n"
                f"/retry {task.id} or /cancel {task.id}",
            )
        for directive in inbox.failed_directives:
            created += self._queue(
                f"failed-directive:{directive.id}",
                f"COULD NOT PLAN your request {directive.id}: {directive.text}\n"
                f"{directive.detail}\n\n/replan {directive.id} to try again",
            )
        for brief in inbox.failed_briefs:
            created += self._queue(
                f"failed-brief:{brief.id}",
                f"COULD NOT PLAN brief {brief.id}: {brief.text}\n{brief.detail}",
            )
        for incident in self._session.exec(select(Incident).order_by(col(Incident.id))):
            if admin.settled(self._session, incident):
                report = admin.incident_report(self._session, incident)
                created += self._queue(
                    f"training:{incident.id}:{crc32(report.encode())}", f"TRAINING REPORT\n{report}"
                )
        for chat in self._session.exec(
            select(ChatMessage).where(col(ChatMessage.status) != ChatStatus.OPEN)
        ):
            captain = chain.captain()
            speaker = agent_label(self._session, captain.id) if captain else "Captain"
            created += self._queue(f"chat:{chat.id}", f"{speaker}: {chat.reply}", urgent=True)
        return created

    def due(self, now: datetime | None = None) -> list[Notification]:
        """Pending notifications that may be sent at ``now``, oldest first."""
        query = (
            select(Notification)
            .where(Notification.status == NotificationStatus.PENDING)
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
            Notification(dedupe_key=key, text=text, urgent=urgent, question_id=question_id)
        )
        self._session.flush()
        return 1
