"""The loop that connects Discord to the owner's commands and notifications."""

import logging
import re
import threading
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.chat.commands import OwnerCommands
from workforce.config import Settings
from workforce.db import session_scope
from workforce.discord.client import DiscordClient, DiscordError, Incoming
from workforce.github.client import GitHubClient
from workforce.notifications import Notifier

log = logging.getLogger(__name__)
# Discord keeps "/" for its own command menu, so commands are typed and shown with "!".
_SLASH_COMMAND = re.compile(r"(?m)(^|(?<=\s))/(?=[a-z])")


def to_discord(text: str) -> str:
    """Show ``/approve 5`` as ``!approve 5``."""
    return _SLASH_COMMAND.sub("!", text)


def from_discord(text: str) -> str:
    """Read ``!approve 5`` as the command ``/approve 5``. Anything else is left as it is."""
    return f"/{text[1:]}" if re.match(r"![a-z]", text) else text


class DiscordBot:
    """Talks to exactly one person, the owner, in a private conversation."""

    def __init__(
        self,
        engine: Engine,
        client: DiscordClient,
        github: GitHubClient,
        settings: Settings,
        *,
        poll_seconds: float = 3,
    ) -> None:
        self._engine = engine
        self._client = client
        self._github = github
        self._settings = settings
        self._owner = settings.discord_owner_user_id
        self._poll_seconds = poll_seconds
        self._channel: int | None = None
        self._seen: int | None = None

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.step()
                stop.wait(self._poll_seconds)
            except DiscordError:
                log.exception("Discord is unreachable; retrying shortly")
                stop.wait(15)
            except Exception:
                log.exception("Unexpected error in the Discord loop; continuing")
                stop.wait(5)

    def step(self) -> None:
        """Handle new messages from the owner, then send any notifications that are due."""
        if self._channel is None:
            self._channel = self._client.open_conversation(self._owner)
        for incoming in self._unhandled(self._channel):
            self._seen = incoming.message_id
            self._receive(self._channel, incoming)
        self._deliver(self._channel)

    def _unhandled(self, channel: int) -> list[Incoming]:
        """The owner's messages not yet dealt with.

        Every message from the owner gets a reply, so after a restart whatever follows the
        bot's own last message is still waiting. Nothing is stored and nothing is missed.
        Empty text means Discord withheld it: the Message Content Intent is switched off.
        """
        messages = self._client.recent(channel, after=self._seen)
        if self._seen is None:
            # If the bot has never spoken here, the conversation is new: answer all of it.
            mine = [m.message_id for m in messages if m.author_id != self._owner]
            self._seen = max(mine, default=0)
            log.info("Connected to Discord; %d message(s) waiting", len(messages) - len(mine))
        return [m for m in messages if m.author_id == self._owner and m.message_id > self._seen]

    def _receive(self, channel: int, incoming: Incoming) -> None:
        if not incoming.text:
            log.warning("A message arrived with no text. Switch on Message Content Intent.")
            return
        with session_scope(self._engine) as session:
            question_id = (
                self._notifier(session).question_for_message(incoming.reply_to_message_id)
                if incoming.reply_to_message_id is not None
                else None
            )
            reply = OwnerCommands(session, self._github).handle(
                from_discord(incoming.text), answering_question=question_id
            )
        if reply:  # ordinary conversation is answered later, by whoever he spoke to
            self._client.send_message(channel, to_discord(reply))

    def _deliver(self, channel: int) -> None:
        with session_scope(self._engine) as session:
            notifier = self._notifier(session)
            notifier.collect()
            for notification in notifier.due():
                text, file = to_discord(notification.text), Path(notification.attachment)
                if notification.attachment and file.is_file():
                    message_id = self._client.send_file(channel, text, file)
                else:
                    message_id = self._client.send_message(channel, text)
                notifier.mark_sent(notification, message_id)
                session.commit()  # never announce the same thing twice after a crash

    def _notifier(self, session: Session) -> Notifier:
        return Notifier(
            session,
            notify_from=self._settings.notify_from,
            notify_until=self._settings.notify_until,
            timezone=self._settings.timezone,
            owner=self._settings.owner_name,
        )
