"""The repository's own checks decide whether a task reaches the owner."""

from dataclasses import replace

import pytest
from sqlmodel import Session, select

from tests.conftest import PR_URL, writes
from workforce.board.service import Board
from workforce.github.client import ChecksState, GitHubError
from workforce.models import Question, Task, TaskStatus, utcnow
from workforce.owner import OwnerDesk
from workforce.workflows.base import Staff
from workforce.workflows.integration import Integration


def passing(name: str = "CI") -> dict:
    return {"name": name, "status": "completed", "conclusion": "success"}


def failing(name: str = "CI") -> dict:
    return {"name": name, "status": "completed", "conclusion": "failure"}


def running(name: str = "CI") -> dict:
    return {"name": name, "status": "in_progress", "conclusion": None}


@pytest.fixture
def gated(make_harness):
    """A company that waits for a pull request's checks, with none of them finished yet."""
    harness = make_harness(ci_gate=True)
    harness.checks[:] = [running()]
    return harness


def ready_for_the_owner(harness, ids) -> int:
    """Work one task all the way to the owner, with everyone approving."""
    harness.runner.script("Ada", writes("src/a.py", "Added the function."))
    harness.runner.script("Quinn", "APPROVE: does what the task asks")
    harness.runner.script("Lena", "APPROVE: ready for the owner")
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="Add a function", created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, TaskStatus.READY, actor="owner")
        session.commit()
        task_id = task.id
    harness.drain()
    return task_id


def look(harness, task_id: int, **changed: object) -> None:
    """Ask GitHub about this task's checks once, as the dispatcher would."""
    staff = (
        Staff(harness.engine, replace(harness.staff.deps, **changed)) if changed else harness.staff
    )
    Integration(harness.engine, staff).run(task_id)


def inbox(harness) -> list[int | None]:
    with Session(harness.engine) as session:
        return [task.id for task in OwnerDesk(session).inbox().awaiting_signoff]


def test_the_owner_is_not_told_until_the_pull_requests_checks_pass(gated, ids):
    task_id = ready_for_the_owner(gated, ids)

    task = gated.task(task_id)
    assert (task.status, task.ci) == (TaskStatus.AWAITING_SIGNOFF, ChecksState.WAITING)
    assert inbox(gated) == []  # the work is done, but it is not his to look at yet

    gated.checks[:] = [passing(), passing("lint")]
    look(gated, task_id)

    assert gated.task(task_id).ci == ChecksState.PASSED
    assert inbox(gated) == [task_id]
    with Session(gated.engine) as session:
        events = [event.detail for event in Board(session).events(task_id)]
    assert "Every check on the pull request passed." in events


def test_a_red_pull_request_goes_back_to_its_author_with_the_reason(gated, ids):
    task_id = ready_for_the_owner(gated, ids)
    gated.checks[:] = [failing(), passing("lint")]

    look(gated, task_id)

    task = gated.task(task_id)
    assert (task.status, task.ci) == (TaskStatus.READY, "")
    assert inbox(gated) == []
    with Session(gated.engine) as session:
        said = Board(session).feedback(task_id)
    assert said == [
        f"CI failed on GitHub. Read the output under Checks on {PR_URL}, "
        "put it right and report again."
    ]


def test_a_pull_request_that_keeps_failing_stops_and_asks(gated, ids):
    task_id = ready_for_the_owner(gated, ids)
    gated.checks[:] = [failing()]

    for _ in range(3):  # sent back, and the same thing happens again
        with Session(gated.engine) as session:
            task = session.get_one(Task, task_id)
            task.status, task.ci = TaskStatus.AWAITING_SIGNOFF, ChecksState.WAITING
            session.commit()
        look(gated, task_id)

    task = gated.task(task_id)
    assert task.status is TaskStatus.BLOCKED
    assert "Sent back 3 times in review" in (task.blocked_reason or "")
    with Session(gated.engine) as session:
        asked = session.exec(select(Question)).all()
    assert any("CI failed on GitHub" in question.text for question in asked)


def test_a_repository_with_no_checks_hands_over_at_once(make_harness, ids):
    harness = make_harness(ci_gate=True)
    harness.checks[:] = []
    task_id = ready_for_the_owner(harness, ids)
    assert harness.task(task_id).ci == ChecksState.NONE
    assert inbox(harness) == [task_id]


def test_checks_that_never_finish_are_given_up_on_rather_than_holding_work_for_ever(gated, ids):
    task_id = ready_for_the_owner(gated, ids)

    look(gated, task_id)  # still running, and not waited long enough
    assert inbox(gated) == []

    look(gated, task_id, ci_wait_minutes=0)

    assert gated.task(task_id).ci == ChecksState.NONE
    assert inbox(gated) == [task_id]
    with Session(gated.engine) as session:
        events = [event.detail for event in Board(session).events(task_id)]
    assert any("had not finished after 0 minutes" in said for said in events)


def test_github_being_unreachable_leaves_the_task_where_it_is(gated, ids, monkeypatch):
    task_id = ready_for_the_owner(gated, ids)

    def refuse(pr_url: str) -> None:
        raise GitHubError("GitHub refused: 503")

    monkeypatch.setattr(gated.staff.deps.github, "checks_on", refuse)
    look(gated, task_id)

    task = gated.task(task_id)
    assert (task.status, task.ci) == (TaskStatus.AWAITING_SIGNOFF, ChecksState.WAITING)
    assert task.ci_looked_at is not None  # it was asked, and will be asked again


def test_github_is_not_asked_about_the_same_task_over_and_over(gated, ids):
    task_id = ready_for_the_owner(gated, ids)
    integration = Integration(gated.engine, gated.staff)

    with Session(gated.engine) as session:
        # The dispatcher already looked once while the task was finishing.
        assert integration.pending(session) == []
        session.get_one(Task, task_id).ci_looked_at = None
        session.commit()
        assert [job.key for job in integration.pending(session)] == [f"ci:{task_id}"]
        session.get_one(Task, task_id).ci_looked_at = utcnow()
        session.commit()
        assert integration.pending(session) == []  # asked a moment ago: not again yet


def test_without_the_gate_nothing_waits(harness, ids):
    harness.checks[:] = [failing()]
    task_id = ready_for_the_owner(harness, ids)
    task = harness.task(task_id)
    assert (task.status, task.ci) == (TaskStatus.AWAITING_SIGNOFF, "")
    assert inbox(harness) == [task_id]
