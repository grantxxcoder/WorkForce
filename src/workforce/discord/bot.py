"""The loop that connects Discord to the owner's commands and notifications."""

import logging
import re
import threading
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session

from workforce import workspaces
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
    """Talks to exactly one person, the owner: in a private conversation for the main
    workspace, and in each other workspace's own channel if it has one. A workspace with
    no channel is told in the private conversation, its messages marked with its name."""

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
        self._private: int | None = None
        self._seen: dict[int, int] = {}  # channel -> the last message dealt with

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
        if self._private is None:
            self._private = self._client.open_conversation(self._owner)
        routes = self._routes(self._private)
        listening: dict[int, int | None] = {}  # channel -> the workspace it speaks for
        for person_id, channel, _ in routes:
            listening.setdefault(channel, person_id if channel != self._private else None)
        for channel, person_id in listening.items():
            for incoming in self._unhandled(channel):
                self._seen[channel] = incoming.message_id
                self._receive(channel, incoming, person_id)
        for person_id, channel, label in routes:
            self._deliver(channel, person_id, label)

    def _routes(self, private: int) -> list[tuple[int | None, int, str]]:
        """Each workspace, the channel it uses, and how its messages are marked there."""
        with session_scope(self._engine) as session:
            routes = []
            for person in workspaces.everyone(session):
                channel = person.discord_channel or private
                marked = person.workspace and channel == private
                label = f"[{workspaces.shown_name(session, person)}] " if marked else ""
                routes.append((workspaces.owner_id(person), channel, label))
            return routes

    def _unhandled(self, channel: int) -> list[Incoming]:
        """The owner's messages not yet dealt with.

        Every message from the owner gets a reply, so after a restart whatever follows the
        bot's own last message is still waiting. Nothing is stored and nothing is missed.
        Empty text means Discord withheld it: the Message Content Intent is switched off.
        """
        seen = self._seen.get(channel)
        messages = self._client.recent(channel, after=seen)
        if seen is None:
            # If the bot has never spoken here, the conversation is new: answer all of it.
            mine = [m.message_id for m in messages if m.author_id != self._owner]
            seen = self._seen[channel] = max(mine, default=0)
            log.info("Listening in %s; %d message(s) waiting", channel, len(messages) - len(mine))
        return [m for m in messages if m.author_id == self._owner and m.message_id > seen]

    def _receive(self, channel: int, incoming: Incoming, person_id: int | None) -> None:
        if not incoming.text:
            log.warning("A message arrived with no text. Switch on Message Content Intent.")
            return
        with session_scope(self._engine) as session:
            question_id = None
            if incoming.reply_to_message_id is not None:
                # A reply belongs to whichever workspace the message it answers came from.
                question_id, person_id = self._notifier(session, person_id).replying_to(
                    incoming.reply_to_message_id, person_id
                )
            reply = OwnerCommands(session, self._github, person_id).handle(
                from_discord(incoming.text), answering_question=question_id
            )
        if reply:  # ordinary conversation is answered later, by whoever he spoke to
            self._client.send_message(channel, to_discord(reply))

    def _deliver(self, channel: int, person_id: int | None, label: str) -> None:
        with session_scope(self._engine) as session:
            notifier = self._notifier(session, person_id)
            notifier.collect()
            for notification in notifier.due():
                text, file = to_discord(label + notification.text), Path(notification.attachment)
                if notification.attachment and file.is_file():
                    message_id = self._client.send_file(channel, text, file)
                else:
                    message_id = self._client.send_message(channel, text)
                notifier.mark_sent(notification, message_id)
                session.commit()  # never announce the same thing twice after a crash

    def _notifier(self, session: Session, person_id: int | None) -> Notifier:
        return Notifier(
            session,
            notify_from=self._settings.notify_from,
            notify_until=self._settings.notify_until,
            timezone=self._settings.timezone,
            owner=self._settings.owner_name,
            person_id=person_id,
        )
