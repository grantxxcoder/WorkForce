"""The owner's side: commands and notifications with quiet hours."""

from datetime import UTC, datetime, time

import httpx
import pytest
from sqlmodel import Session, select

from tests.conftest import writes
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.chat.commands import HELP, OwnerCommands
from workforce.github.auth import StaticTokenProvider
from workforce.github.client import GitHubClient, GitHubError
from workforce.models import (
    Activity,
    Agent,
    Brief,
    ChatMessage,
    Directive,
    Notification,
    PlanStatus,
    Question,
    QuestionStatus,
    Task,
    Team,
)
from workforce.models import TaskStatus as S
from workforce.notifications import Notifier
from workforce.office import office_state
from workforce.workflows.planning import _describe_teams

PR = "https://github.com/acme/demo/pull/7"


class FakeGitHub:
    def __init__(self) -> None:
        self.merged: list[str] = []
        self.refuse_with: str | None = None

    def merge_pull_request(self, pr_url: str) -> None:
        if self.refuse_with:
            raise GitHubError(self.refuse_with)
        self.merged.append(pr_url)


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


def test_a_request_goes_straight_to_the_captains_planning(engine, say):
    assert say("/request Add a greeting to Demo") == "Sent to the Captain as request 1."
    assert get(engine, Directive, 1).text == "Add a greeting to Demo"
    assert say("/request") == "Not done: /request <what you want done>"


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
    assert "Members: Engineer 1, Engineer 2, Lena (Lead), QA" in report
    assert "#1 [in_qa] Add greeting (Engineer 1)" in report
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


def test_dropblocked_without_confirm_lists_and_cancels_nothing(engine, ids, say):
    first = make_task(engine, ids, status=S.BLOCKED)
    second = make_task(engine, ids, status=S.BLOCKED)
    reply = say("/dropblocked")
    assert f"Blocked: task {first}, Add greeting: boom" in reply
    assert f"Blocked: task {second}, Add greeting: boom" in reply
    assert "/dropblocked confirm" in reply
    assert get(engine, Task, first).status is S.BLOCKED
    assert get(engine, Task, second).status is S.BLOCKED


def test_dropblocked_confirm_cancels_every_blocked_task_and_only_those(
    engine, ids, say, monkeypatch
):
    from workforce.owner import OwnerDesk

    first = make_task(engine, ids, status=S.BLOCKED)
    second = make_task(engine, ids, status=S.BLOCKED)
    ready = make_task(engine, ids, status=S.READY)
    signoff = make_task(engine, ids)
    calls: list[tuple[int, str]] = []
    real = OwnerDesk.cancel

    def spy(self, task_id, reason=""):
        calls.append((task_id, reason))
        return real(self, task_id, reason)

    monkeypatch.setattr(OwnerDesk, "cancel", spy)
    reply = say("/dropblocked confirm")
    assert calls == [(first, "Dropped by the owner"), (second, "Dropped by the owner")]
    assert f"Dropped task {first}: Add greeting" in reply
    assert f"Dropped task {second}: Add greeting" in reply
    assert get(engine, Task, first).status is S.CANCELLED
    assert get(engine, Task, second).status is S.CANCELLED
    assert get(engine, Task, ready).status is S.READY
    assert get(engine, Task, signoff).status is S.AWAITING_SIGNOFF


def test_dropblocked_with_nothing_blocked_says_so(engine, ids, say):
    make_task(engine, ids, status=S.READY)
    make_task(engine, ids)
    assert say("/dropblocked") == "Nothing is blocked."
    assert say("/dropblocked confirm") == "Nothing is blocked."


def test_dropblocked_rejects_other_arguments(engine, ids, say):
    task_id = make_task(engine, ids, status=S.BLOCKED)
    assert say("/dropblocked now") == "Not done: Use: /dropblocked [confirm]"
    assert get(engine, Task, task_id).status is S.BLOCKED


def test_plain_words_about_dropping_all_blocked_tasks_cancel_nothing(engine, ids, say):
    first = make_task(engine, ids, status=S.BLOCKED)
    second = make_task(engine, ids, status=S.BLOCKED)
    assert say("drop all blocked tasks") == ""
    assert get(engine, Task, first).status is S.BLOCKED
    assert get(engine, Task, second).status is S.BLOCKED
    with Session(engine) as session:
        assert [m.text for m in session.exec(select(ChatMessage))] == ["drop all blocked tasks"]


def test_dropblocked_carries_on_when_one_cancel_fails(engine, ids, say, monkeypatch):
    from workforce.board.service import BoardError
    from workforce.owner import OwnerDesk

    first = make_task(engine, ids, status=S.BLOCKED)
    second = make_task(engine, ids, status=S.BLOCKED)
    real = OwnerDesk.cancel

    def flaky(self, task_id, reason=""):
        if task_id == first:
            raise BoardError("cannot cancel right now")
        return real(self, task_id, reason)

    monkeypatch.setattr(OwnerDesk, "cancel", flaky)
    reply = say("/dropblocked confirm")
    assert f"Dropped task {second}: Add greeting" in reply
    assert f"Not dropped: task {first}, Add greeting: cannot cancel right now" in reply
    assert get(engine, Task, first).status is S.BLOCKED
    assert get(engine, Task, second).status is S.CANCELLED


def test_reassign_and_create_task(engine, ids, say):
    task_id = make_task(engine, ids, status=S.READY)
    assert say(f"/reassign {task_id} bo") == "Task 1 is now assigned to Engineer 2."
    assert say(f"/reassign {task_id} Cy") == "Not done: Cy is not on the team that owns task 1"
    assert say(f"/reassign {task_id} Zed") == "Not done: There is nobody called 'Zed'"

    assert say("/task Ada: Fix the typo") == "Created task 2 for Engineer 1."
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


def test_a_retired_team_leaves_the_office_status_and_the_captains_list(engine, ids, say):
    reply = say("/retire beta")
    assert reply.startswith("Retired Beta: it gets no more work and has left the office.")
    with Session(engine) as session:
        assert session.get_one(Team, ids.beta).retired
        rooms = [room["name"] for room in office_state(session)["rooms"]]
        assert "Alpha" in rooms and "Beta" not in rooms
        assert "Beta" not in _describe_teams(session)
    assert "Team Beta" not in say("/status")
    assert say("/brief Beta: Do it").startswith("Not done: There is no team called 'Beta'")
    assert say("/pause all").startswith("Paused: Alpha.")


def test_retiring_cancels_unfinished_work_and_keeps_what_was_done(engine, ids, say):
    say("/task Cy: Half done")
    say("/task Cy: Finished")
    with Session(engine) as session:
        finished = session.get_one(Task, 2)
        finished.status = S.DONE
        session.add(finished)
        session.commit()
    assert "1 unfinished task(s) were cancelled" in say("/retire Beta")
    with Session(engine) as session:
        assert session.get_one(Task, 1).status is S.CANCELLED
        assert session.get_one(Task, 2).status is S.DONE


def test_a_team_with_someone_working_cannot_be_retired(engine, ids, say):
    with Session(engine) as session:
        session.add(Activity(agent_id=ids.cy, about="task:1"))
        session.commit()
    assert say("/retire Beta").startswith("Not done: Someone on Beta is working right now.")
    with Session(engine) as session:
        assert not session.get_one(Team, ids.beta).retired


def test_a_retired_team_starts_no_work_until_it_is_restored(harness, engine, ids, say):
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    say("/retire Alpha")
    assert say("/retire Alpha") == "Not done: Alpha is already retired"
    assert say("/restore Alpha") == "Alpha is back."
    assert say("/restore Alpha") == "Not done: Alpha is not retired"
    say("/task Ada: Do it")
    with Session(engine) as session:
        team = session.get_one(Team, ids.alpha)
        team.retired = True  # as if retired the moment after the task was given
        session.add(team)
        session.commit()
    harness.drain()
    assert harness.runner.calls == [] and harness.task(1).status is S.READY
    say("/restore Alpha")
    harness.drain()
    assert harness.task(1).status is S.AWAITING_SIGNOFF


def test_ask_gets_a_reply_from_the_captain_based_on_the_status_report(harness, engine, ids, say):
    make_task(engine, ids)
    harness.runner.script("Cap", "One task is waiting for your sign-off.")
    assert say("/ask What is everyone doing?") == ""  # the Captain replies in his own time
    harness.drain()

    prompt = harness.runner.requests_for("Cap")[0].prompt
    assert "the owner now says:\nWhat is everyone doing?" in prompt
    assert "#1 [awaiting_signoff] Add greeting (Engineer 1)" in prompt
    assert get(engine, ChatMessage, 1).reply == "One task is waiting for your sign-off."
    with Session(engine) as session:
        notifier = notifier_for(session)
        notifier.collect()
        # A reply to the owner is sent at any hour; the sign-off ping waits for morning.
        night = notifier.due(at("03:00"))
        assert [n.text for n in night] == ["Cap: One task is waiting for your sign-off."]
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
    assert texts[0].startswith(
        "Cap (Captain) needs a decision from you about no specific item (question 1):"
    )
    assert texts[0].endswith("Just reply to this message with your answer.")
    assert texts[1].startswith(
        "this one is ready for you to look over.\n\nTask 1: Add greeting [awaiting_signoff]"
    )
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
    say("/request Add a theme")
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
    assert say("/retrain Ada") == "Not done: Use: /retrain <agent name or role> <drill> [condition]"
    assert say("/retrain Ada nothing").startswith("Not done: There is no Coach drill")
    with Session(engine) as session:
        standard = session.exec(select(Incident)).one()
        assert (standard.kind, standard.detail) == ("standard", "Keep reports short")


def test_the_owner_sets_how_agents_write_to_him(harness, engine, ids, say):
    from workforce.style import DEFAULT_OWNER_STYLE
    from workforce.workflows.base import load_actor

    assert say("/style") == f"How agents write to you:\n{DEFAULT_OWNER_STYLE}"
    assert "at most 5 short bullet points" in DEFAULT_OWNER_STYLE
    assert say("/style " + "x" * 2001).startswith("Not done: Keep the style under 2000")

    def first_prompt() -> str:
        with Session(engine) as session:
            actor = load_actor(session, ids.ada)
        return harness.staff.system_prompt(actor)

    assert f"Writing for the owner. Whatever he will read {'(the summary'}" in first_prompt()
    assert DEFAULT_OWNER_STYLE in first_prompt()
    assert say("/style Two lines at most.").startswith("Done.")
    changed = first_prompt()
    assert "follows this:\nTwo lines at most." in changed and DEFAULT_OWNER_STYLE not in changed
    say("/style reset")
    assert DEFAULT_OWNER_STYLE in first_prompt()


def test_the_owner_adds_and_removes_rules_on_a_role(engine, say):
    assert say("/lessons") == "No lessons have been added to any role."
    assert say("/lesson-add engineer: Always report in bullets.") == (
        "Added to Engineer. It applies from their next piece of work."
    )
    assert say("/lesson-add Poet: x").startswith("Not done: There is no role called 'Poet'. Roles:")
    assert say("/lesson-add QA:").startswith("Not done: Say what the rule is")
    # Shown as "#1" so a chat app cannot renumber the list and hide the real number.
    assert say("/lessons") == "#1 Engineer: Always report in bullets."
    assert say("/lesson-remove #1") == "Removed: Always report in bullets."
    assert say("/lesson-remove 1").startswith("Not done: There is no lesson 1")


def test_a_request_can_be_withdrawn_before_it_is_planned(engine, ids, say):
    say("/request 22.x")
    assert say("/withdraw 1") == "Request 1 withdrawn."
    assert say("/withdraw 1").startswith("Not done: Request 1 has already been planned")
    assert say("/withdraw 99") == "Not done: Request 99 does not exist"
    assert get(engine, Directive, 1).detail == "Withdrawn by the owner"


def test_withdrawing_a_request_closes_the_captains_question_about_it(harness, engine, say):
    say("/request 22.x")
    harness.runner.script("Cap", '{"question": "What should I do with 22.x?"}')
    harness.drain()
    assert "Question 1 from Cap (Captain)" in say("/inbox")
    say("/withdraw 1")
    assert say("/inbox") == "Nothing needs you right now."
    harness.drain()
    assert harness.runner.order == ["Cap"]  # and the Captain is not asked to plan it again


def test_the_captain_and_a_lead_can_say_there_is_nothing_to_do(harness, engine, ids, say):
    say("/request Ignore my last message.")
    harness.runner.script("Cap", '{"decision": "none", "reason": "The owner withdrew it."}')
    say("/brief Alpha: Add the footer that is already there.")
    harness.runner.script("Lena", '{"decision": "none", "reason": "The footer already exists."}')
    harness.drain()
    assert get(engine, Directive, 1).status is PlanStatus.PLANNED
    assert get(engine, Directive, 1).detail == "Nothing to do: The owner withdrew it."
    assert get(engine, Brief, 1).detail == "Nothing to do: The footer already exists."
    assert say("/inbox") == "Nothing needs you right now."


def test_workers_are_known_by_role_and_can_be_addressed_that_way(engine, ids):
    with Session(engine) as session:
        task = Board(session).create_task(team_id=ids.alpha, title="T", created_by="owner")
        session.commit()
        commands = OwnerCommands(session, GitHubClient.__new__(GitHubClient))
        # Alpha has two Engineers, so they are numbered; within the task's team that is exact.
        assert commands.handle(f"/reassign {task.id} Engineer 2") == (
            f"Task {task.id} is now assigned to Engineer 2."
        )
        assert session.get_one(Task, task.id).assignee_id == ids.bo
        assert commands.handle(f"/reassign {task.id} ada").endswith("assigned to Engineer 1.")
        unclear = commands.handle(f"/reassign {task.id} Engineer")
        assert "could be several people (Engineer 1, Engineer 2)" in unclear
        assert commands.handle("/task QA: Check the docs") == "Created task 2 for QA."
        assert "Lena (Lead)" in commands.handle("/status")  # Leads keep their names
        assert "Ada" not in commands.handle("/status")
