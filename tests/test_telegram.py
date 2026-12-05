"""The owner's side: commands, notifications with quiet hours, and the Telegram loop."""

from datetime import UTC, datetime, time

import httpx
import pytest
from sqlmodel import Session, select

from tests.conftest import writes
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.config import Settings
from workforce.github.auth import StaticTokenProvider
from workforce.github.client import GitHubClient, GitHubError
from workforce.models import (
    Agent,
    Brief,
    ChatMessage,
    Directive,
    Notification,
    NotificationStatus,
    Question,
    QuestionStatus,
    Task,
    Team,
)
from workforce.models import TaskStatus as S
from workforce.notifications import Notifier
from workforce.telegram.bot import TelegramBot
from workforce.telegram.client import Incoming, TelegramClient, TelegramError
from workforce.telegram.commands import HELP, OwnerCommands

OWNER_CHAT = 111
PR = "https://github.com/acme/demo/pull/7"


class FakeGitHub:
    def __init__(self) -> None:
        self.merged: list[str] = []
        self.refuse_with: str | None = None

    def merge_pull_request(self, pr_url: str) -> None:
        if self.refuse_with:
            raise GitHubError(self.refuse_with)
        self.merged.append(pr_url)


class FakeTelegram:
    def __init__(self) -> None:
        self.inbox: list[Incoming] = []
        self.sent: list[tuple[int, str]] = []

    def receive(self, text: str, *, chat_id: int = OWNER_CHAT, reply_to: int | None = None) -> None:
        self.inbox.append(Incoming(len(self.inbox) + 1, chat_id, text, reply_to))

    def get_updates(self, *, offset: int, timeout: int) -> list[Incoming]:
        return [incoming for incoming in self.inbox if incoming.update_id >= offset]

    def send_message(self, chat_id: int, text: str) -> int:
        self.sent.append((chat_id, text))
        return 1000 + len(self.sent)

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.sent]


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def say(engine, github):
    """Send one message as the owner and return the reply."""

    def send(text: str, *, answering: int | None = None) -> str:
        with Session(engine) as session:
            reply = OwnerCommands(session, github).handle(text, answering_question=answering)
            session.commit()
            return reply

    return send


def make_task(engine, ids, *, status: S = S.AWAITING_SIGNOFF, agent: int | None = None) -> int:
    with Session(engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="Add greeting", created_by="owner")
        board.assign(task.id, agent or ids.ada, actor="owner")
        task.status, task.pr_url, task.branch = status, PR, "wf/ada/task-1"
        task.blocked_reason = "boom" if status is S.BLOCKED else None
        session.add(task)
        session.commit()
        return task.id


def ask_owner(engine, ids, text: str = "Which language?") -> int:
    with Session(engine) as session:
        question = ChainOfCommand(session).ask(session.get_one(Agent, ids.cap), text)
        session.commit()
        return question.id


def get(engine, model, row_id):
    with Session(engine) as session:
        return session.get_one(model, row_id)


# --- commands -------------------------------------------------------------------------


def test_a_plain_message_becomes_a_request_for_the_captain(engine, say):
    assert say("Add a greeting to Demo") == "Sent to the Captain as request 1."
    assert get(engine, Directive, 1).text == "Add a greeting to Demo"


def test_help_and_unknown_commands(say):
    assert say("/help") == HELP
    assert say("/start") == HELP
    assert say("/dance now").startswith("Unknown command /dance.")
    assert say("/STATUS@my_workforce_bot").startswith("Captain: Cap (Captain)")


def test_status_lists_teams_members_and_unfinished_tasks(engine, ids, say):
    make_task(engine, ids, status=S.IN_QA)
    say("/pause Beta")
    report = say("/status")
    assert "Team Alpha (code, project Demo)" in report
    assert "Members: Ada (Engineer), Bo (Engineer), Lena (Lead), Quinn (QA)" in report
    assert "#1 [in_qa] Add greeting (Ada (Engineer))" in report
    assert "Team Beta [PAUSED]" in report and "No unfinished tasks." in report
    assert report.endswith("Waiting on the owner: 0 item(s).")


def test_inbox_lists_everything_waiting(engine, ids, say):
    assert say("/inbox") == "Nothing needs you right now."
    ask_owner(engine, ids)
    make_task(engine, ids)
    make_task(engine, ids, status=S.BLOCKED)
    inbox = say("/inbox")
    assert "Question 1 from Cap (Captain): Which language?" in inbox
    assert f"Sign-off: task 1, Add greeting: {PR}" in inbox
    assert "Blocked: task 2, Add greeting: boom" in inbox


def test_answering_by_command_or_by_replying(engine, ids, say):
    first, second = ask_owner(engine, ids), ask_owner(engine, ids, "Which repo?")
    assert say(f"/answer {first} French") == f"Answered question {first}. The work resumes."
    assert say("The Demo repo", answering=second).startswith(f"Answered question {second}")
    assert get(engine, Question, first).answer == "French"
    assert get(engine, Question, second).answer == "The Demo repo"
    assert say(f"/answer {first} again").startswith("Not done:")
    assert say("/answer French") == "Not done: Usage: /answer <question id> <answer>"


def test_a_command_sent_as_a_reply_is_still_a_command(engine, ids, say):
    question = ask_owner(engine, ids)
    assert say("/inbox", answering=question).startswith("Question 1")
    assert get(engine, Question, question).status is QuestionStatus.OPEN


def test_approve_merges_the_pull_request_and_marks_the_task_done(engine, ids, say, github):
    task_id = make_task(engine, ids)
    assert say(f"/approve {task_id}") == "Merged and done: task 1, Add greeting."
    assert github.merged == [PR]
    assert get(engine, Task, task_id).status is S.DONE


def test_approve_changes_nothing_when_github_refuses(engine, ids, say, github):
    task_id = make_task(engine, ids)
    github.refuse_with = "GitHub refused to merge pull request 7: checks are failing"
    assert say(f"/approve {task_id}") == f"Not done: {github.refuse_with}"
    assert get(engine, Task, task_id).status is S.AWAITING_SIGNOFF


def test_approve_only_works_at_signoff(engine, ids, say, github):
    task_id = make_task(engine, ids, status=S.IN_QA)
    assert say(f"/approve {task_id}") == "Not done: Task 1 is in_qa, not awaiting sign-off"
    assert say("/approve") == "Not done: Usage: /approve <task id>"
    assert say("/approve 99") == "Not done: Task 99 does not exist"
    assert github.merged == []


def test_reject_retry_and_cancel(engine, ids, say):
    signoff = make_task(engine, ids)
    blocked = make_task(engine, ids, status=S.BLOCKED)
    assert say(f"/reject {signoff} rename the module") == "Task 1 sent back with your feedback."
    with Session(engine) as session:
        assert Board(session).feedback(signoff) == ["rename the module"]
    assert say(f"/retry {blocked}") == "Task 2 is back in ready."
    assert say(f"/cancel {signoff} not needed") == "Task 1 cancelled."
    assert get(engine, Task, signoff).status is S.CANCELLED
    assert say(f"/reject {signoff}") == "Not done: Usage: /reject <task id> <what to change>"


def test_reassign_and_create_task(engine, ids, say):
    task_id = make_task(engine, ids, status=S.READY)
    assert say(f"/reassign {task_id} bo") == "Task 1 is now assigned to Bo (Engineer)."
    assert say(f"/reassign {task_id} Cy") == "Not done: Cy is not on the team that owns task 1"
    assert say(f"/reassign {task_id} Zed") == "Not done: There is no agent called 'Zed'"

    assert say("/task Ada: Fix the typo") == "Created task 2 for Ada (Engineer)."
    created = get(engine, Task, 2)
    assert (created.title, created.status, created.assignee_id) == (
        "Fix the typo",
        S.READY,
        ids.ada,
    )
    assert say("/task Lena: Plan it") == "Not done: Lena is not a worker; tasks go to workers"
    assert say("/task Ada Fix it") == "Not done: Usage: /task <agent name>: <title>"


def test_brief_goes_straight_to_a_lead(engine, say):
    assert say("/brief alpha: Add a farewell") == "Brief 1 sent to the Lead of alpha."
    assert get(engine, Brief, 1).created_by == "owner"
    assert say("/brief Gamma: x") == "Not done: There is no team called 'Gamma'. Teams: Alpha, Beta"


def test_pause_and_resume(engine, ids, say):
    assert say("/pause Alpha").startswith("Paused: Alpha.")
    assert get(engine, Team, ids.alpha).paused and not get(engine, Team, ids.beta).paused
    assert say("/pause all").startswith("Paused: Alpha, Beta.")
    assert say("/resume all") == "Resumed: Alpha, Beta."
    assert not get(engine, Team, ids.alpha).paused
    assert say("/pause") == "Not done: Name a team, or say all"


def test_a_paused_team_starts_no_new_work(harness, ids, say):
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    say("/task Ada: Do it")
    say("/pause Alpha")
    harness.drain()
    assert harness.runner.calls == [] and harness.task(1).status is S.READY

    say("/resume Alpha")
    harness.drain()
    assert harness.task(1).status is S.AWAITING_SIGNOFF


def test_ask_gets_a_reply_from_the_captain_based_on_the_status_report(harness, engine, ids, say):
    make_task(engine, ids)
    harness.runner.script("Cap", "One task is waiting for your sign-off.")
    assert say("/ask What is everyone doing?") == "Asked the Captain. The reply will follow."
    harness.drain()

    prompt = harness.runner.requests_for("Cap")[0].prompt
    assert "The owner says to you:\nWhat is everyone doing?" in prompt
    assert "#1 [awaiting_signoff] Add greeting (Ada (Engineer))" in prompt
    assert get(engine, ChatMessage, 1).reply == "One task is waiting for your sign-off."
    with Session(engine) as session:
        notifier = notifier_for(session)
        notifier.collect()
        # A reply to the owner is sent at any hour; the sign-off ping waits for morning.
        night = notifier.due(at("03:00"))
        assert [n.text for n in night] == ["Cap (Captain): One task is waiting for your sign-off."]
        assert len(notifier.due(at("09:00"))) == 2
    assert say("/ask") == "Not done: Say what to ask: /ask <question>"


# --- notifications --------------------------------------------------------------------


def notifier_for(session: Session, **overrides) -> Notifier:
    options = {"notify_from": time(7), "notify_until": time(16), "timezone": "Europe/London"}
    return Notifier(session, **{**options, **overrides})


def at(clock: str, month: int = 12) -> datetime:
    """A UTC moment whose London wall-clock time is ``clock`` (winter by default)."""
    hour, minute = map(int, clock.split(":"))
    summer = month in range(4, 10)
    return datetime(2026, month, 4, hour - (1 if summer else 0), minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("clock", "allowed"),
    [("06:59", False), ("07:00", True), ("12:00", True), ("15:59", True), ("16:00", False)],
)
def test_notifications_only_go_out_between_seven_and_four(engine, ids, clock, allowed):
    ask_owner(engine, ids)
    with Session(engine) as session:
        notifier = notifier_for(session)
        notifier.collect()
        assert bool(notifier.due(at(clock))) is allowed
        assert bool(notifier.due(at(clock, month=6))) is allowed  # summer time too


def test_each_event_is_announced_once_with_what_to_do_next(engine, ids):
    question = ask_owner(engine, ids)
    make_task(engine, ids)
    make_task(engine, ids, status=S.BLOCKED)
    with Session(engine) as session:
        notifier = notifier_for(session)
        assert notifier.collect() == 3
        assert notifier.collect() == 0
        texts = [notification.text for notification in notifier.due(at("09:00"))]
        session.commit()
    assert texts[0].startswith("QUESTION 1 from Cap (Captain), about no specific item:")
    assert texts[0].endswith("Reply to this message to answer.")
    assert texts[1].startswith("READY FOR SIGN-OFF\nTask 1: Add greeting [awaiting_signoff]")
    assert f"Pull request: {PR}" in texts[1]
    assert texts[1].endswith("/approve 1 to merge it, or /reject 1 <what to change>")
    assert texts[2].endswith("boom\n\n/retry 2 or /cancel 2")
    assert get(engine, Notification, 1).question_id == question


def test_work_that_returns_to_signoff_is_announced_again(engine, ids, say):
    task_id = make_task(engine, ids)
    with Session(engine) as session:
        assert notifier_for(session).collect() == 1
        session.commit()
    say(f"/reject {task_id} redo")
    with Session(engine) as session:
        task = session.get_one(Task, task_id)
        task.status, task.review_rounds = S.AWAITING_SIGNOFF, 1
        session.add(task)
        session.commit()
        assert notifier_for(session).collect() == 1


# --- the Telegram loop ----------------------------------------------------------------


@pytest.fixture
def bot_setup(engine, github):
    def build(notify_from: time = time(0), notify_until: time = time(23, 59, 59)):
        telegram = FakeTelegram()
        settings = Settings(
            telegram_bot_token="t",
            telegram_owner_chat_id=OWNER_CHAT,
            notify_from=notify_from,
            notify_until=notify_until,
        )
        return TelegramBot(engine, telegram, github, settings), telegram

    return build


def test_owner_messages_are_handled_and_answered(engine, bot_setup):
    bot, telegram = bot_setup()
    telegram.receive("Add a greeting")
    telegram.receive("/inbox")
    bot.step()
    bot.step()  # already-handled messages are not handled twice
    assert telegram.sent == [
        (OWNER_CHAT, "Sent to the Captain as request 1."),
        (OWNER_CHAT, "Nothing needs you right now."),
    ]
    with Session(engine) as session:
        assert len(session.exec(select(Directive)).all()) == 1


def test_anyone_else_is_ignored(engine, bot_setup):
    bot, telegram = bot_setup()
    telegram.receive("/pause all", chat_id=999)
    telegram.receive("Do my bidding", chat_id=999)
    bot.step()
    assert telegram.sent == []
    with Session(engine) as session:
        assert session.exec(select(Directive)).all() == []
        assert not any(team.paused for team in session.exec(select(Team)))


def test_replying_to_a_question_message_answers_that_question(engine, ids, bot_setup):
    bot, telegram = bot_setup()
    first, second = ask_owner(engine, ids), ask_owner(engine, ids, "Which repo?")
    bot.step()
    assert [text.split(" from")[0] for text in telegram.texts] == ["QUESTION 1", "QUESTION 2"]
    bot.step()
    assert len(telegram.sent) == 2  # sent once, not on every loop

    second_message_id = get(engine, Notification, 2).telegram_message_id
    telegram.receive("The Demo repo", reply_to=second_message_id)
    bot.step()
    assert telegram.texts[-1] == "Answered question 2. The work resumes."
    assert get(engine, Question, second).answer == "The Demo repo"
    assert get(engine, Question, first).status is QuestionStatus.OPEN


def test_outside_hours_notifications_wait_but_replies_do_not(engine, ids, bot_setup):
    bot, telegram = bot_setup(notify_from=time(0), notify_until=time(0))  # never in hours
    ask_owner(engine, ids)
    telegram.receive("/inbox")
    bot.step()
    assert telegram.texts == ["Question 1 from Cap (Captain): Which language?"]
    assert get(engine, Notification, 1).status is NotificationStatus.PENDING

    in_hours, _ = bot_setup()
    in_hours._client = telegram
    in_hours._offset = 99
    in_hours.step()
    assert telegram.texts[-1].startswith("QUESTION 1 from Cap (Captain)")
    assert get(engine, Notification, 1).status is NotificationStatus.SENT


# --- the real clients, against fake servers --------------------------------------------


def telegram_client(handler) -> TelegramClient:
    return TelegramClient(httpx.Client(transport=httpx.MockTransport(handler)), "TOKEN")


def test_telegram_client_reads_updates():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/botTOKEN/getUpdates"
        result = [
            {"update_id": 5, "message": {"chat": {"id": 111}, "text": "hi"}},
            {
                "update_id": 6,
                "message": {
                    "chat": {"id": 111},
                    "text": "yes",
                    "reply_to_message": {"message_id": 42},
                },
            },
            {"update_id": 7, "message": {"chat": {"id": 111}, "photo": []}},
        ]
        return httpx.Response(200, json={"ok": True, "result": result})

    updates = telegram_client(handler).get_updates(offset=5, timeout=1)
    assert updates == [
        Incoming(5, 111, "hi", None),
        Incoming(6, 111, "yes", 42),
        Incoming(7, 111, "", None),
    ]


def test_telegram_client_splits_long_messages_and_reports_errors():
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})

    assert telegram_client(handler).send_message(111, "x" * 9000) == 1
    assert [len(chunk) for chunk in sent] == [4000, 4000, 1000]

    def failing(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    with pytest.raises(TelegramError, match="Unauthorized"):
        telegram_client(failing).send_message(111, "hi")


def test_github_client_squash_merges_and_explains_refusals():
    calls: list[tuple[str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.content))
        if "pulls/8" in request.url.path:
            return httpx.Response(405, json={"message": "Pull Request is not mergeable"})
        return httpx.Response(200, json={"merged": True})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = GitHubClient(http, StaticTokenProvider("tok"), "https://api.github.test")
    client.merge_pull_request(PR)
    assert calls == [("/repos/acme/demo/pulls/7/merge", b'{"merge_method":"squash"}')]
    with pytest.raises(GitHubError, match="pull request 8: Pull Request is not mergeable"):
        client.merge_pull_request("https://github.com/acme/demo/pull/8")
    with pytest.raises(GitHubError, match="Not a pull request link"):
        client.merge_pull_request("https://example.com/nothing")

    client.update_pull_request_body(PR, "New description")
    assert calls[-1] == ("/repos/acme/demo/pulls/7", b'{"body":"New description"}')
    with pytest.raises(GitHubError, match="update pull request 8"):
        client.update_pull_request_body("https://github.com/acme/demo/pull/8", "x")


def test_replan_command(engine, say):
    say("Add a theme")
    assert say("/replan 1") == "Not done: Request 1 is open; only failed ones are replanned"
    assert say("/replan") == "Not done: Usage: /replan <request id>"


def test_standards_and_retraining_from_chat(engine, ids, say):
    from tests.test_training import coach_seed
    from workforce.models import Incident
    from workforce.seed import seed

    assert say("/standard Keep reports short").startswith("Not done: A standard needs")
    with Session(engine) as session:
        seed(session, coach_seed())
        session.commit()
    assert say("/standard Keep reports short") == (
        "Standard 1 passed to the Coach. /training shows how it goes."
    )
    assert say("/retrain Ada") == "Not done: Use: /retrain <agent name> <drill> [condition]"
    assert say("/retrain Ada nothing").startswith("Not done: There is no Coach drill")
    with Session(engine) as session:
        standard = session.exec(select(Incident)).one()
        assert (standard.kind, standard.detail) == ("standard", "Keep reports short")
