"""Discord: the owner's messages in, notifications out, in one private conversation."""

import json
from datetime import time

import httpx
import pytest
from sqlmodel import Session, select

from tests.test_chat import FakeGitHub, ask_owner, make_task
from workforce.config import Settings
from workforce.discord.bot import DiscordBot, from_discord, to_discord
from workforce.discord.client import DiscordClient, DiscordError, Incoming
from workforce.models import Directive, Question, QuestionStatus
from workforce.models import TaskStatus as S

OWNER, BOT, CHANNEL = 111, 999, 5


class FakeDiscord:
    def __init__(self) -> None:
        self.history: list[Incoming] = []
        self.opened: list[int] = []

    def say(self, text: str, *, author: int = OWNER, reply_to: int | None = None) -> int:
        self.history.append(Incoming(len(self.history) + 1, author, text, reply_to))
        return len(self.history)

    def open_conversation(self, user_id: int) -> int:
        self.opened.append(user_id)
        return CHANNEL

    def recent(self, channel_id: int, *, after: int | None = None) -> list[Incoming]:
        assert channel_id == CHANNEL
        return [m for m in self.history if after is None or m.message_id > after]

    def send_message(self, channel_id: int, text: str) -> int:
        return self.say(text, author=BOT)

    @property
    def sent(self) -> list[str]:
        return [m.text for m in self.history if m.author_id == BOT]


@pytest.fixture
def setup(engine):
    def build(discord: FakeDiscord | None = None):
        discord = discord or FakeDiscord()
        settings = Settings(
            discord_bot_token="t",
            discord_owner_user_id=OWNER,
            notify_from=time(0),
            notify_until=time(23, 59, 59),
        )
        return DiscordBot(engine, discord, FakeGitHub(), settings), discord

    return build


def test_owner_messages_are_handled_once_and_commands_use_an_exclamation_mark(engine, setup):
    bot, discord = setup()
    bot.step()  # started; nothing said yet
    discord.say("!request Add a greeting")
    discord.say("!inbox")
    bot.step()
    bot.step()
    assert discord.sent == ["Sent to the Captain as request 1.", "Nothing needs you right now."]
    assert discord.opened == [OWNER]  # the conversation is opened once
    discord.say("!help")
    bot.step()
    assert "!approve <task id>" in discord.sent[-1] and "/approve" not in discord.sent[-1]
    with Session(engine) as session:
        assert len(session.exec(select(Directive)).all()) == 1


def test_after_a_restart_only_unanswered_messages_are_handled(engine, setup):
    bot, discord = setup()
    bot.step()
    discord.say("!request First request")
    bot.step()
    discord.say("!request Sent while the bot was down")
    restarted, _ = setup(discord)
    restarted.step()
    assert discord.sent == [f"Sent to the Captain as request {n}." for n in (1, 2)]


def test_a_message_sent_before_the_bot_first_started_is_answered(engine, setup):
    discord = FakeDiscord()
    discord.say("!inbox")
    bot, _ = setup(discord)
    bot.step()
    assert discord.sent == ["Nothing needs you right now."]


def test_nobody_else_is_obeyed(engine, setup):
    bot, discord = setup()
    discord.say("anchor", author=BOT)
    discord.say("!pause all", author=222)
    bot.step()
    assert discord.sent == ["anchor"]


def test_notifications_arrive_and_a_reply_answers_the_question(engine, ids, setup):
    question = ask_owner(engine, ids)
    task = make_task(engine, ids, status=S.AWAITING_SIGNOFF)
    bot, discord = setup()
    bot.step()
    asked, signoff = discord.history
    assert asked.text.startswith("Grant, Cap (Captain) needs a decision from you")
    assert f"!approve {task} to merge it, or !reject {task} <what to change>" in signoff.text
    discord.say("Python", reply_to=asked.message_id)
    bot.step()
    assert discord.sent[-1] == f"Answered question {question}. The work resumes."
    with Session(engine) as session:
        assert session.get_one(Question, question).status is QuestionStatus.ANSWERED
    bot.step()
    assert len(discord.sent) == 3  # nothing is announced twice


def test_only_commands_are_rewritten():
    assert from_discord("!approve 5") == "/approve 5"
    assert from_discord("! what a day") == "! what a day"
    assert from_discord("Hello!") == "Hello!"
    assert to_discord("/retry 2 or /cancel 2\nsee docs/setup.md and and/or") == (
        "!retry 2 or !cancel 2\nsee docs/setup.md and and/or"
    )


def test_the_client_speaks_discords_api():
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else dict(request.url.params)
        calls.append((request.method, request.url.path, body))
        assert request.headers["Authorization"] == "Bot secret"
        if request.url.path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": "5"})
        if request.method == "GET":
            newest_first = [
                {"id": "12", "author": {"id": "111"}, "content": "second",
                 "message_reference": {"message_id": "10"}},
                {"id": "11", "author": {"id": "999"}, "content": "first"},
            ]  # fmt: skip
            return httpx.Response(200, json=newest_first)
        return httpx.Response(200, json={"id": str(100 + len(calls))})

    client = DiscordClient(
        httpx.Client(transport=httpx.MockTransport(handler)), "secret", "https://d"
    )
    assert client.open_conversation(111) == 5
    assert client.recent(5, after=10) == [
        Incoming(11, 999, "first", None),
        Incoming(12, 111, "second", 10),
    ]
    first = client.send_message(5, "x" * 2500)
    assert calls[0] == ("POST", "/users/@me/channels", {"recipient_id": "111"})
    assert calls[1] == ("GET", "/channels/5/messages", {"limit": "50", "after": "10"})
    assert [len(body["content"]) for _, _, body in calls[2:]] == [1900, 600]
    assert first == 103


def test_a_refused_call_raises_without_leaking_the_token():
    transport = httpx.MockTransport(lambda request: httpx.Response(401, json={"message": "no"}))
    client = DiscordClient(httpx.Client(transport=transport), "secret", "https://d")
    with pytest.raises(DiscordError, match=r"401 no \(code \?\)") as caught:
        client.open_conversation(1)
    assert "secret" not in str(caught.value)
