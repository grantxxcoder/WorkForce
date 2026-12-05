"""The loop that connects Telegram to the owner's commands and notifications."""

import logging
import threading

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.config import Settings
from workforce.db import session_scope
from workforce.github.client import GitHubClient
from workforce.notifications import Notifier
from workforce.telegram.client import Incoming, TelegramClient, TelegramError
from workforce.telegram.commands import OwnerCommands

log = logging.getLogger(__name__)


class TelegramBot:
    """Talks to exactly one person: the owner. Everyone else is ignored."""

    def __init__(
        self,
        engine: Engine,
        client: TelegramClient,
        github: GitHubClient,
        settings: Settings,
        *,
        poll_timeout: int = 5,
    ) -> None:
        self._engine = engine
        self._client = client
        self._github = github
        self._settings = settings
        self._owner = settings.telegram_owner_chat_id
        self._poll_timeout = poll_timeout
        self._offset = 0

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.step()
            except TelegramError:
                log.exception("Telegram is unreachable; retrying shortly")
                stop.wait(10)
            except Exception:
                log.exception("Unexpected error in the Telegram loop; continuing")
                stop.wait(5)

    def step(self) -> None:
        """Handle new messages from the owner, then send any notifications that are due."""
        for incoming in self._client.get_updates(offset=self._offset, timeout=self._poll_timeout):
            self._offset = incoming.update_id + 1
            self._receive(incoming)
        self._deliver()

    def _receive(self, incoming: Incoming) -> None:
        if incoming.chat_id != self._owner:
            log.warning("Ignored a message from chat %s, which is not the owner", incoming.chat_id)
            return
        if not incoming.text:
            return
        with session_scope(self._engine) as session:
            question_id = (
                self._notifier(session).question_for_message(incoming.reply_to_message_id)
                if incoming.reply_to_message_id is not None
                else None
            )
            reply = OwnerCommands(session, self._github).handle(
                incoming.text, answering_question=question_id
            )
        self._client.send_message(self._owner, reply)

    def _deliver(self) -> None:
        with session_scope(self._engine) as session:
            notifier = self._notifier(session)
            notifier.collect()
            for notification in notifier.due():
                message_id = self._client.send_message(self._owner, notification.text)
                notifier.mark_sent(notification, message_id)
                session.commit()  # never announce the same thing twice after a crash

    def _notifier(self, session: Session) -> Notifier:
        return Notifier(
            session,
            notify_from=self._settings.notify_from,
            notify_until=self._settings.notify_until,
            timezone=self._settings.timezone,
        )
