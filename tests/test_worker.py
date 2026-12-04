from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session

from tests.conftest import git
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.board.service import Board
from workforce.github.auth import StaticTokenProvider
from workforce.github.client import GitHubClient
from workforce.models import Task
from workforce.models import TaskStatus as S
from workforce.worker import TaskWorker, WorkerDeps
from workforce.workspace.git import GitWorkspace

PR_URL = "https://github.test/acme/demo/pull/7"


class FakeRunner:
    def __init__(self, act: Callable[[AgentRequest], AgentOutcome]) -> None:
        self._act = act
        self.requests: list[AgentRequest] = []

    def run(self, request: AgentRequest) -> AgentOutcome:
        self.requests.append(request)
        return self._act(request)


@pytest.fixture
def pulls() -> list[dict]:
    return []


@pytest.fixture
def make_worker(engine, remote: Path, tmp_path: Path, pulls):
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        pulls.append(json.loads(request.content))
        return httpx.Response(201, json={"html_url": PR_URL})

    tokens = StaticTokenProvider("")
    http = httpx.Client(transport=httpx.MockTransport(handler))

    def build(act: Callable[[AgentRequest], AgentOutcome]) -> tuple[TaskWorker, FakeRunner]:
        runner = FakeRunner(act)
        deps = WorkerDeps(
            runner=runner,
            git=GitWorkspace(
                repos_dir=tmp_path / "repos",
                worktrees_dir=tmp_path / "worktrees",
                remote_base=str(remote.parent.parent),
            ),
            github=GitHubClient(http, tokens, "https://api.github.test"),
            tokens=tokens,
        )
        return TaskWorker(engine, deps), runner

    return build


@pytest.fixture
def task_id(engine, ids) -> int:
    with Session(engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="Add greeting!", created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, S.READY, actor="owner")
        board.claim_next_ready(actor="dispatcher")
        session.commit()
        return task.id


def load(engine, task_id: int) -> Task:
    with Session(engine) as session:
        return session.get_one(Task, task_id)


def remote_branches(remote: Path) -> list[str]:
    return git(remote, "branch", "--format=%(refname:short)").split()


def writes(path: str, summary: str = "Added it.") -> Callable[[AgentRequest], AgentOutcome]:
    def act(request: AgentRequest) -> AgentOutcome:
        target = request.worktree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("hello\n")
        return AgentOutcome(ok=True, summary=summary, cost_usd=0.25, turns=3)

    return act


def test_successful_task_ends_in_review_with_a_pull_request(
    engine, make_worker, task_id, remote, pulls
):
    worker, runner = make_worker(writes("src/greeting.py"))
    worker.run(task_id)

    task = load(engine, task_id)
    branch = f"wf/ada/task-{task_id}-add-greeting"
    assert (task.status, task.pr_url, task.branch) == (S.IN_REVIEW, PR_URL, branch)
    assert task.cost_usd == pytest.approx(0.25)
    assert branch in remote_branches(remote)
    assert git(remote, "show", f"{branch}:src/greeting.py") == "hello\n"
    assert git(remote, "log", "-1", "--format=%an", branch).strip() == "Ada"
    assert pulls == [
        {
            "head": branch,
            "base": "main",
            "title": "Add greeting!",
            "body": f"Task #{task_id}, by Ada (Engineer).\n\nAdded it.",
        }
    ]

    request = runner.requests[0]
    assert request.allowed_tools == ["Read", "Edit", "Write"]
    assert request.write_scope == ["src/*", "README.md"]
    assert not request.worktree.exists()  # the worktree is cleaned up afterwards


def blocked_without_delivery(engine, task_id, remote, pulls) -> str:
    task = load(engine, task_id)
    assert task.status is S.BLOCKED
    assert task.pr_url is None
    assert remote_branches(remote) == ["main"]
    assert pulls == []
    return task.blocked_reason or ""


def test_changes_outside_write_scope_are_discarded(engine, make_worker, task_id, remote, pulls):
    worker, _ = make_worker(writes("ci/deploy.yml"))
    worker.run(task_id)
    assert "ci/deploy.yml" in blocked_without_delivery(engine, task_id, remote, pulls)


def test_no_changes_blocks_the_task(engine, make_worker, task_id, remote, pulls):
    worker, _ = make_worker(lambda _: AgentOutcome(ok=True, summary="Nothing to do."))
    worker.run(task_id)
    assert "no changes" in blocked_without_delivery(engine, task_id, remote, pulls)


def test_a_question_blocks_the_task_even_if_files_changed(
    engine, make_worker, task_id, remote, pulls
):
    worker, _ = make_worker(writes("src/x.py", summary="QUESTION: which greeting?"))
    worker.run(task_id)
    reason = blocked_without_delivery(engine, task_id, remote, pulls)
    assert reason == "QUESTION: which greeting?"


def test_agent_error_blocks_the_task_and_keeps_the_cost(
    engine, make_worker, task_id, remote, pulls
):
    worker, _ = make_worker(
        lambda _: AgentOutcome(ok=False, summary="error_max_budget_usd", cost_usd=5.0)
    )
    worker.run(task_id)
    assert "error_max_budget_usd" in blocked_without_delivery(engine, task_id, remote, pulls)
    assert load(engine, task_id).cost_usd == pytest.approx(5.0)


def test_unexpected_failure_blocks_the_task(engine, make_worker, task_id, remote, pulls):
    def explode(_: AgentRequest) -> AgentOutcome:
        raise RuntimeError("boom")

    worker, _ = make_worker(explode)
    worker.run(task_id)
    assert blocked_without_delivery(engine, task_id, remote, pulls) == "RuntimeError: boom"


def test_a_blocked_task_can_be_retried(engine, make_worker, task_id, remote):
    make_worker(lambda _: AgentOutcome(ok=True, summary="Nothing."))[0].run(task_id)
    with Session(engine) as session:
        board = Board(session)
        board.transition(task_id, S.READY, actor="owner")
        board.claim_next_ready(actor="dispatcher")
        session.commit()
    make_worker(writes("src/greeting.py"))[0].run(task_id)
    assert load(engine, task_id).status is S.IN_REVIEW
