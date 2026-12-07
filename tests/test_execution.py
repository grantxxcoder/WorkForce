import pytest
from sqlmodel import Session, select

from tests.conftest import PR_URL, git, writes
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.board.service import Board
from workforce.models import Question, QuestionStatus
from workforce.models import TaskStatus as S
from workforce.workflows.execution import Execution


@pytest.fixture
def task_id(engine, ids) -> int:
    with Session(engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="Add greeting!", created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, S.READY, actor="owner")
        session.commit()
        return task.id


def run(harness, task_id: int, step) -> None:
    harness.runner.script("Ada", step)
    Execution(harness.engine, harness.staff).run(task_id)


def test_successful_task_goes_to_qa_with_a_pull_request(harness, task_id):
    run(harness, task_id, writes("src/greeting.py", "Added it.\nNOTE: greetings live in src/"))

    task = harness.task(task_id)
    branch = f"wf/ada/task-{task_id}-add-greeting"
    assert (task.status, task.pr_url, task.branch) == (S.IN_QA, PR_URL, branch)
    assert task.summary == "Added it."
    assert task.cost_usd == pytest.approx(0.25)
    assert git(harness.remote, "show", f"{branch}:src/greeting.py") == "hello\n"
    assert git(harness.remote, "log", "-1", "--format=%an", branch).strip() == "Engineer 1"
    assert harness.pulls == [
        {
            "head": branch,
            "base": "main",
            "title": "Add greeting!",
            "body": f"Task #{task_id}, by Engineer 1.\n\nAdded it.",
        }
    ]

    request = harness.runner.requests_for("Ada")[0]
    assert request.allowed_tools == ["Read", "Edit", "Write"]
    assert request.write_scope == ["src/*", "README.md"]
    assert not request.worktree.exists()  # the worktree is cleaned up afterwards
    assert "greetings live in src/" in harness.staff.deps.memory.agent_notes("Ada")


def blocked_without_delivery(harness, task_id: int) -> str:
    task = harness.task(task_id)
    assert task.status is S.BLOCKED
    assert task.pr_url is None
    assert harness.remote_branches() == ["main"]
    assert harness.pulls == []
    return task.blocked_reason or ""


def test_changes_outside_write_scope_are_discarded(harness, task_id):
    run(harness, task_id, writes("ci/deploy.yml"))
    assert "ci/deploy.yml" in blocked_without_delivery(harness, task_id)


def test_no_changes_blocks_the_task(harness, task_id):
    run(harness, task_id, "Nothing to do.")
    assert "no changes" in blocked_without_delivery(harness, task_id)


def test_agent_error_blocks_the_task_and_keeps_the_cost(harness, task_id):
    run(
        harness,
        task_id,
        lambda _: AgentOutcome(ok=False, summary="error_max_budget_usd", cost_usd=5.0),
    )
    assert "error_max_budget_usd" in blocked_without_delivery(harness, task_id)
    assert harness.task(task_id).cost_usd == pytest.approx(5.0)


def test_unexpected_failure_blocks_the_task(harness, task_id):
    def explode(_: AgentRequest) -> AgentOutcome:
        raise RuntimeError("boom")

    run(harness, task_id, explode)
    assert blocked_without_delivery(harness, task_id) == "RuntimeError: boom"


def test_a_question_blocks_the_task_and_goes_to_the_lead(harness, task_id, ids):
    run(harness, task_id, writes("src/x.py", summary="QUESTION: which greeting?"))
    assert "which greeting?" in blocked_without_delivery(harness, task_id)
    with Session(harness.engine) as session:
        question = session.exec(select(Question)).one()
        assert (question.asker_id, question.recipient_id) == (ids.ada, ids.lena)
        assert (question.task_id, question.status) == (task_id, QuestionStatus.OPEN)


def test_a_task_that_is_not_ready_is_left_alone(harness, task_id):
    with Session(harness.engine) as session:
        Board(session).transition(task_id, S.BACKLOG, actor="owner")
        session.commit()
    Execution(harness.engine, harness.staff).run(task_id)
    assert harness.task(task_id).status is S.BACKLOG
    assert harness.runner.calls == []
