import pytest
from sqlmodel import Session

from workforce.board.service import Board, BoardError, InvalidTransitionError, NotFoundError
from workforce.models import TaskStatus as S


@pytest.fixture
def board(engine):
    with Session(engine, expire_on_commit=False) as session:
        yield Board(session)


def ready_task(board: Board, team: int, agent: int, title: str = "t") -> int:
    task = board.create_task(team_id=team, title=title, created_by="owner")
    board.assign(task.id, agent, actor="owner")
    board.transition(task.id, S.READY, actor="owner")
    return task.id


def test_new_task_starts_in_backlog_and_is_logged(board, ids):
    task = board.create_task(team_id=ids.alpha, title="Do it", created_by="owner")
    assert task.status is S.BACKLOG
    assert task.project_id == ids.project
    assert [event.kind for event in board.events(task.id)] == ["created"]


def test_create_task_for_unknown_team_fails(board):
    with pytest.raises(NotFoundError):
        board.create_task(team_id=99, title="x", created_by="owner")


def test_invalid_transition_is_rejected(board, ids):
    task = board.create_task(team_id=ids.alpha, title="x", created_by="owner")
    with pytest.raises(InvalidTransitionError):
        board.transition(task.id, S.DONE, actor="owner")


def test_done_is_terminal(board, ids):
    task_id = ready_task(board, ids.alpha, ids.ada)
    for status in (S.IN_PROGRESS, S.IN_QA, S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF, S.DONE):
        board.transition(task_id, status, actor="owner")
    with pytest.raises(InvalidTransitionError):
        board.transition(task_id, S.READY, actor="owner")


def test_cannot_start_unassigned_task(board, ids):
    task = board.create_task(team_id=ids.alpha, title="x", created_by="owner")
    board.transition(task.id, S.READY, actor="owner")
    with pytest.raises(BoardError):
        board.transition(task.id, S.IN_PROGRESS, actor="owner")


def test_cannot_assign_agent_from_another_team(board, ids):
    task = board.create_task(team_id=ids.alpha, title="x", created_by="owner")
    with pytest.raises(BoardError):
        board.assign(task.id, ids.cy, actor="owner")


def test_blocking_records_reason_and_unblocking_clears_it(board, ids):
    task_id = ready_task(board, ids.alpha, ids.ada)
    board.transition(task_id, S.IN_PROGRESS, actor="Ada")
    task = board.transition(task_id, S.BLOCKED, actor="Ada", detail="QUESTION: which file?")
    assert task.blocked_reason == "QUESTION: which file?"
    assert board.transition(task_id, S.READY, actor="owner").blocked_reason is None


def test_with_status_lists_matching_tasks_oldest_first(board, ids):
    first = ready_task(board, ids.alpha, ids.ada, "first")
    second = ready_task(board, ids.alpha, ids.bo, "second")
    board.create_task(team_id=ids.alpha, title="still in backlog", created_by="owner")
    assert [task.id for task in board.with_status(S.READY)] == [first, second]


def test_feedback_is_collected_in_order(board, ids):
    task_id = ready_task(board, ids.alpha, ids.ada)
    task = board.get_task(task_id)
    board.log(task, "Quinn", "feedback", "add tests")
    board.log(task, "Quinn", "qa", "looks right")
    board.log(task, "Lena", "feedback", "rename it")
    assert board.feedback(task_id) == ["add tests", "rename it"]


def test_release_interrupted_blocks_in_progress_tasks(board, ids):
    task_id = ready_task(board, ids.alpha, ids.ada)
    board.transition(task_id, S.IN_PROGRESS, actor="Ada")
    assert board.release_interrupted(actor="d") == 1
    assert board.get_task(task_id).status is S.BLOCKED


def test_retry_returns_a_task_to_the_stage_it_was_blocked_in(board, ids):
    task_id = ready_task(board, ids.alpha, ids.ada)
    with pytest.raises(BoardError):
        board.retry(task_id, actor="owner")  # not blocked

    board.transition(task_id, S.IN_PROGRESS, actor="Ada")
    board.transition(task_id, S.BLOCKED, actor="Ada", detail="boom")
    assert board.retry(task_id, actor="owner").status is S.READY

    for status in (S.IN_PROGRESS, S.IN_QA, S.IN_LEAD_REVIEW):
        board.transition(task_id, status, actor="x")
    board.transition(task_id, S.BLOCKED, actor="Lena", detail="no verdict")
    assert board.retry(task_id, actor="owner").status is S.IN_LEAD_REVIEW


def test_a_task_can_be_retried_only_three_times(board, ids):
    task_id = ready_task(board, ids.alpha, ids.ada)
    for attempt in range(3):
        board.transition(task_id, S.IN_PROGRESS, actor="Ada")
        board.transition(task_id, S.BLOCKED, actor="Ada", detail=f"boom {attempt}")
        board.retry(task_id, actor="owner")
    board.transition(task_id, S.IN_PROGRESS, actor="Ada")
    board.transition(task_id, S.BLOCKED, actor="Ada", detail="boom again")

    with pytest.raises(BoardError, match="retried 3 times, which is the limit"):
        board.retry(task_id, actor="owner")
    assert board.get_task(task_id).status is S.BLOCKED
    retries = [event.detail for event in board.events(task_id) if event.kind == "retry"]
    assert retries == ["1 of 3", "2 of 3", "3 of 3"]
