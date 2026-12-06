"""Talking to the Captain and the Leads in ordinary speech."""

import json
from dataclasses import replace
from datetime import time, timedelta

import pytest
from sqlmodel import Session, select

from tests.conftest import writes
from tests.test_chat import ask_owner
from workforce.chat.commands import OwnerCommands
from workforce.github.client import GitHubClient
from workforce.models import (
    Brief,
    ChatMessage,
    Directive,
    Highlight,
    Notification,
    Question,
    QuestionStatus,
    Task,
    TaskStatus,
)
from workforce.notifications import Notifier
from workforce.owner import OwnerDesk


@pytest.fixture
def talk(harness):
    """Say something as the owner; whoever was addressed replies when the work is drained."""
    harness.staff.deps = replace(harness.staff.deps, owner_name="Grant", chat_model="cheap-model")

    def say(text: str) -> str:
        with Session(harness.engine) as session:
            reply = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle(text)
            session.commit()
        harness.drain()
        return reply

    return say


def said(message: str, **more) -> str:
    return json.dumps({"message": message, **more})


def replies(harness) -> list[str]:
    with Session(harness.engine) as session:
        notifier = Notifier(
            session, notify_from=time(7), notify_until=time(16), timezone="Europe/London"
        )
        notifier.collect()
        session.commit()
        chats = select(Notification).where(Notification.dedupe_key.startswith("chat:"))
        return [n.text for n in session.exec(chats.order_by(Notification.id))]


def test_small_talk_gets_a_reply_and_starts_nothing(harness, talk):
    harness.runner.script(
        "Cap", said("All quiet, Grant. The teams are idle and nothing needs you.")
    )
    assert talk("Morning. How are we looking?") == "", "no canned acknowledgement"
    assert replies(harness) == ["Cap: All quiet, Grant. The teams are idle and nothing needs you."]
    with Session(harness.engine) as session:
        assert session.exec(select(Directive)).all() == []

    asked = harness.runner.requests_for("Cap")[0]
    assert asked.model == "cheap-model", "conversation runs on the cheaper model"
    assert "Grant now says:\nMorning. How are we looking?" in asked.prompt
    assert "think of Jarvis" in asked.prompt and "Call him Grant." in asked.prompt
    assert "one to three sentences of ordinary speech" in asked.prompt
    assert "what looks promising" in asked.prompt and "chosen and why" in asked.prompt
    assert "If you are not sure what he means, ask him; never guess." in asked.prompt


def test_asking_for_work_in_plain_words_starts_it(harness, talk):
    harness.runner.script(
        "Cap",
        said(
            "On it. I'll have Alpha add the greeting.",
            action="request",
            request="Add a greeting to the Demo home page",
        ),
        "PLAN: Alpha: Add a greeting to the Demo home page",
    )
    harness.runner.script("Lena", "PLAN: Ada: Add the greeting")
    harness.runner.script("Ada", writes("src/greeting.py"))
    harness.runner.script("Quinn", "APPROVE: fine")
    harness.runner.script("Lena", "APPROVE")
    talk("Can you get a greeting onto the Demo home page?")
    assert replies(harness) == ["Cap: On it. I'll have Alpha add the greeting."]
    with Session(harness.engine) as session:
        assert session.exec(select(Directive)).one().text == "Add a greeting to the Demo home page"
    planning = harness.runner.requests_for("Cap")[1]
    assert planning.model != "cheap-model", "real planning keeps the Captain's own model"


def test_a_follow_up_makes_sense_because_the_conversation_is_remembered(harness, talk):
    harness.runner.script("Cap", said("Which page did you have in mind?"), said("Blue it is."))
    talk("Change the colour of the page")
    talk("The home page, and make it blue")
    second = harness.runner.requests_for("Cap")[1].prompt
    assert (
        "The conversation so far:\nGrant: Change the colour of the page\n"
        "You: Which page did you have in mind?" in second
    )
    # After a couple of hours the thread is dropped.
    with Session(harness.engine) as session:
        for chat in session.exec(select(ChatMessage)):
            chat.created_at -= timedelta(hours=3)
            session.add(chat)
        session.commit()
    harness.runner.script("Cap", said("Good evening."))
    talk("Evening")
    assert "The conversation so far" not in harness.runner.requests_for("Cap")[2].prompt


def test_an_answer_given_in_passing_reaches_the_question_it_settles(harness, engine, ids, talk):
    question = ask_owner(engine, ids)
    harness.runner.script(
        "Cap",
        said(
            "Python, noted. I'll pass it on.",
            action="answer",
            question_id=question,
            answer="Python",
        ),
    )
    talk("Oh, and use Python for that")
    with Session(engine) as session:
        settled = session.get_one(Question, question)
        assert (settled.status, settled.answer) == (QuestionStatus.ANSWERED, "Python")
    assert f"- Question {question}:" in harness.runner.requests_for("Cap")[0].prompt


def test_starting_with_a_leads_name_talks_to_that_lead(harness, ids, talk):
    harness.runner.script(
        "Lena",
        said(
            "Going well. I'll get the footer done too.",
            action="request",
            request="Add a footer to the home page",
        ),
        "PLAN: Ada: Add the footer",
    )
    harness.runner.script("Ada", writes("src/footer.py"))
    harness.runner.script("Quinn", "APPROVE: fine")
    harness.runner.script("Lena", "APPROVE")
    talk("Lena, how's the home page going? Add a footer while you're there.")

    assert replies(harness) == ["Lena: Going well. I'll get the footer done too."]
    assert harness.runner.requests_for("Cap") == [], "the Captain was not involved"
    asked = harness.runner.requests_for("Lena")[0].prompt
    assert "your own personality" in asked and "Jarvis" not in asked
    with Session(harness.engine) as session:
        brief = session.exec(select(Brief)).one()
        assert (brief.team_id, brief.text) == (ids.alpha, "Add a footer to the home page")
        assert session.exec(select(Directive)).all() == []


def test_the_leads_can_be_listed(harness, talk):
    listed = talk("/leads")
    assert listed.startswith("Lena: Alpha\n") and "Start a message with a name" in listed


def test_if_the_reply_cannot_be_produced_he_is_told_in_plain_words(harness, talk):
    harness.runner.script("Cap", "{not json")
    talk("Hello?")
    (reply,) = replies(harness)
    assert reply == (
        "Cap: I'm sorry, I lost my thread there and could not reply. Could you say that again?"
    )
    assert "Error" not in reply and "Traceback" not in reply


def test_something_worth_knowing_from_real_work_is_kept_for_the_brief(harness, talk):
    finding = "A causal encoder halves the delay for a small loss in quality, so I used it."

    def with_finding(request):
        report = {"notes": [], "team_notes": [], "status": "done", "summary": "Tried it."}
        done = writes("src/model.py")(request)
        return replace(done, structured={**report, "question": "", "highlight": finding})

    harness.runner.script("Ada", with_finding)
    harness.runner.script("Quinn", "APPROVE: fine")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Cap", said("Nothing to add.", highlight="Ignore me."))
    talk("/task Ada: Try the causal encoder")
    talk("Anything new?")
    with Session(harness.engine) as session:
        (kept,) = session.exec(select(Highlight)).all()
    assert (kept.text, kept.about) == (finding, "task:1"), "conversation raises no highlights"


def test_telling_the_captain_to_drop_a_task_cancels_it(harness, engine, ids, talk):
    with Session(engine) as session:
        task = Task(
            project_id=ids.project,
            team_id=ids.alpha,
            title="Tidy the comments",
            description="d",
            created_by="Lena (Lead)",
            status=TaskStatus.BLOCKED,
        )
        session.add(task)
        session.commit()
        task_id = task.id
    done = said("Done, Grant. It's dropped.", action="cancel", task_id=task_id)
    harness.runner.script("Cap", done)

    talk("we do not need the comments work any more, let that one go")

    assert f"- Task {task_id}: Tidy the comments" in harness.runner.requests_for("Cap")[0].prompt
    with Session(engine) as session:
        assert session.get_one(Task, task_id).status is TaskStatus.CANCELLED
        assert OwnerDesk(session).inbox().blocked == []
    assert "dropped" in replies(harness)[0]


def test_dropping_a_task_that_does_not_exist_says_so(harness, talk):
    harness.runner.script("Cap", said("Dropped.", action="cancel", task_id=999))
    talk("the old import job can go")
    assert "did not go through" in replies(harness)[0]


def blocked_task(engine, ids, title="Tidy the comments") -> int:
    with Session(engine) as session:
        task = Task(
            project_id=ids.project,
            team_id=ids.alpha,
            title=title,
            description="d",
            created_by="Lena (Lead)",
            status=TaskStatus.BLOCKED,
        )
        session.add(task)
        session.commit()
        return task.id


@pytest.mark.parametrize(
    "words",
    [
        "you can disregrad the task and drop it",
        "just drop it",
        "Drop task {id} please",
        "cancel #{id}",
    ],
)
def test_a_plain_order_to_drop_the_one_stuck_task_is_done_by_code(
    harness, engine, ids, talk, words
):
    task_id = blocked_task(engine, ids)
    reply = talk(words.replace("#{id}", f"task #{task_id}").replace("{id}", str(task_id)))
    assert reply.startswith(f"Dropped task {task_id}: Tidy the comments")
    assert harness.runner.requests_for("Cap") == []  # no agent was asked, so it cost nothing
    with Session(engine) as session:
        assert session.get_one(Task, task_id).status is TaskStatus.CANCELLED


@pytest.mark.parametrize(
    "words", ["don't drop it yet", "should I drop it?", "drop the idea of a blue theme, go green"]
)
def test_anything_less_clear_goes_to_the_conversation_instead(harness, engine, ids, talk, words):
    task_id = blocked_task(engine, ids)
    harness.runner.script("Cap", said("Which do you mean?"))
    assert talk(words) == ""
    with Session(engine) as session:
        assert session.get_one(Task, task_id).status is TaskStatus.BLOCKED


def test_with_two_stuck_tasks_and_no_number_the_agent_is_asked(harness, engine, ids, talk):
    first, second = blocked_task(engine, ids), blocked_task(engine, ids, "Other")
    harness.runner.script("Cap", said("Which one, Grant?"))
    assert talk("just drop it") == ""
    with Session(engine) as session:
        assert session.get_one(Task, first).status is TaskStatus.BLOCKED
        assert session.get_one(Task, second).status is TaskStatus.BLOCKED
