"""A failed task climbs the ladder before anyone is told."""

import pytest
from sqlmodel import Session

from tests.conftest import writes
from workforce.board.service import Board
from workforce.ladder import bigger
from workforce.models import Agent, AgentKind, Role, Task, TaskStatus
from workforce.owner import OwnerDesk

LADDER = ("small", "test-model", "large")  # the test roles run on "test-model"


def start(harness, ids, *, files=(), assignee=None, title="Write the guide") -> int:
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title=title, created_by="owner", files=files)
        board.assign(task.id, assignee or ids.ada, actor="owner")
        board.transition(task.id, TaskStatus.READY, actor="owner")
        session.commit()
        return task.id


def ticks(harness, count: int) -> None:
    """Run the workers this many rounds, stopping short of the review that would follow."""
    for _ in range(count):
        harness.dispatcher.tick()
        harness.dispatcher.wait_idle()


def test_a_failure_is_retried_with_what_went_wrong_before_anyone_hears(make_harness, ids):
    harness = make_harness(ladder=True, model_ladder=LADDER)
    harness.runner.script("Ada", "I looked and changed nothing.", writes("src/a.py"))
    task_id = start(harness, ids)

    ticks(harness, 2)

    first, second = harness.runner.requests_for("Ada")
    assert "An earlier attempt at this task failed" not in first.prompt
    assert "Agent made no changes. It said: I looked and changed nothing." in second.prompt
    assert (first.model, second.model) == ("test-model", "test-model")
    task = harness.task(task_id)
    assert (task.status, task.attempts, task.last_failure) == (TaskStatus.IN_QA, 1, "")
    with Session(harness.engine) as session:
        assert OwnerDesk(session).inbox().blocked == []


def test_the_last_try_is_on_a_larger_model_and_then_the_lead_is_asked(make_harness, ids):
    harness = make_harness(ladder=True, model_ladder=LADDER)
    harness.runner.script("Ada", "Nothing.", "Still nothing.", "No.")
    harness.runner.script("Lena", "ESCALATE")
    harness.runner.script("Cap", "ESCALATE")
    task_id = start(harness, ids)

    harness.drain()

    assert [r.model for r in harness.runner.requests_for("Ada")] == [
        "test-model",
        "test-model",
        "large",
    ]
    task = harness.task(task_id)
    assert (task.status, task.attempts, task.asked_up) == (TaskStatus.BLOCKED, 2, True)
    lead_was_asked = harness.runner.requests_for("Lena")[0].prompt
    assert "keeps failing" in lead_was_asked and "It said: No." in lead_was_asked
    with Session(harness.engine) as session:
        inbox = OwnerDesk(session).inbox()
        # It reached the owner as a question with the worker's own words, not as a stuck task.
        assert len(inbox.questions) == 1 and "keeps failing" in inbox.questions[0].text
        assert inbox.blocked == []


def test_the_leads_answer_gives_one_more_try_and_nobody_else_hears(make_harness, ids):
    def with_advice(request):
        assert "Edit src/a.py only" in request.prompt
        assert "It said: No." in request.prompt  # still told what went wrong
        return writes("src/a.py")(request)

    harness = make_harness(ladder=True, model_ladder=LADDER)
    harness.runner.script("Ada", "Nothing.", "Still nothing.", "No.", with_advice)
    harness.runner.script("Lena", "ANSWER: Edit src/a.py only.")
    task_id = start(harness, ids)

    ticks(harness, 5)

    assert harness.runner.order[:5] == ["Ada", "Ada", "Ada", "Lena", "Ada"]
    assert harness.runner.requests_for("Ada")[3].model == "large"
    task = harness.task(task_id)
    assert task.status is TaskStatus.IN_QA
    assert harness.runner.requests_for("Cap") == []
    with Session(harness.engine) as session:
        inbox = OwnerDesk(session).inbox()
        assert (inbox.questions, inbox.blocked) == ([], [])


def test_after_the_answer_a_failure_goes_straight_to_the_owner(make_harness, ids):
    harness = make_harness(ladder=True, model_ladder=LADDER)
    harness.runner.script("Ada", "Nothing.", "Still nothing.", "No.", "Again no.")
    harness.runner.script("Lena", "ANSWER: Try src/a.py.")
    task_id = start(harness, ids)

    harness.drain()

    task = harness.task(task_id)
    assert task.status is TaskStatus.BLOCKED
    assert task.blocked_reason == "Agent made no changes. It said: Again no."
    assert len(harness.runner.requests_for("Lena")) == 1  # asked once, never twice
    with Session(harness.engine) as session:
        assert [t.id for t in OwnerDesk(session).inbox().blocked] == [task_id]


def test_with_no_larger_model_the_ladder_is_one_rung_shorter(make_harness, ids):
    harness = make_harness(ladder=True, model_ladder=("small", "test-model"))
    harness.runner.script("Ada", "Nothing.", "Still nothing.")
    harness.runner.script("Lena", "ESCALATE")
    harness.runner.script("Cap", "ESCALATE")
    task_id = start(harness, ids)
    harness.drain()
    assert len(harness.runner.requests_for("Ada")) == 2
    assert harness.task(task_id).status is TaskStatus.BLOCKED
    assert harness.task(task_id).asked_up
    assert bigger("test-model", LADDER) == "large" and bigger("large", LADDER) == "large"
    assert bigger("unlisted", LADDER) == "unlisted"


def test_waiting_for_an_answer_is_not_a_failure(make_harness, ids):
    harness = make_harness(ladder=True, model_ladder=LADDER)
    harness.runner.script("Ada", "QUESTION: Which guide?")
    task_id = start(harness, ids)
    harness.dispatcher.tick()
    harness.dispatcher.wait_idle()
    task = harness.task(task_id)
    assert (task.status, task.attempts) == (TaskStatus.BLOCKED, 0)
    assert len(harness.runner.requests_for("Ada")) == 1


@pytest.fixture
def docs_writer(engine, ids) -> int:
    with Session(engine) as session:
        role = Role(
            name="Documenter",
            purpose="p",
            instructions="i",
            model="test-model",
            allowed_tools=["Read", "Edit", "Write"],
            write_scope=["docs/*"],
        )
        session.add(role)
        session.flush()
        writer = Agent(name="Dex", kind=AgentKind.WORKER, role_id=role.id, team_id=ids.alpha)
        session.add(writer)
        session.commit()
        return writer.id


def test_work_given_to_someone_who_may_not_do_it_is_handed_on_by_code(
    make_harness, ids, docs_writer
):
    """Task 15, as it should have gone: no question, no blocked task, no owner."""
    harness = make_harness(ladder=True, model_ladder=LADDER)
    harness.runner.script("Dex", "These files are outside what I may edit.")
    harness.runner.script("Ada", writes("src/server.py", "Added the comments."))
    task_id = start(harness, ids, files=["src/server.py"], assignee=docs_writer)

    ticks(harness, 2)

    task = harness.task(task_id)
    assert (task.status, task.assignee_id, task.rerouted) == (TaskStatus.IN_QA, ids.ada, True)
    assert task.attempts == 0  # being handed on is not a failed try
    assert "outside what I may edit" in harness.runner.requests_for("Ada")[0].prompt
    with Session(harness.engine) as session:
        assert OwnerDesk(session).inbox().blocked == []


def test_a_task_is_handed_on_only_once_and_only_when_its_files_are_known(
    make_harness, ids, docs_writer
):
    harness = make_harness(ladder=True, model_ladder=("test-model",))
    harness.runner.script("Dex", "Not mine.", "Still not mine.")
    harness.runner.script("Lena", "ESCALATE")
    harness.runner.script("Cap", "ESCALATE")
    unknown = start(harness, ids, assignee=docs_writer)  # no files listed: stays put
    harness.drain()
    task = harness.task(unknown)
    assert (task.assignee_id, task.rerouted, task.status) == (
        docs_writer,
        False,
        TaskStatus.BLOCKED,
    )
    with Session(harness.engine) as session:
        assert session.get_one(Task, unknown).attempts == 1
