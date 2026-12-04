import copy
import threading

import pytest
from sqlmodel import Session, select

from tests.conftest import SEED
from workforce.board.service import Board
from workforce.dispatcher import Dispatcher
from workforce.models import Agent, Role
from workforce.models import TaskStatus as S
from workforce.seed import SeedError, seed


def test_seeding_twice_updates_in_place(engine):
    data = copy.deepcopy(SEED)
    data["roles"][0]["purpose"] = "Write better code."
    with Session(engine) as session:
        seed(session, data)
        session.commit()
        assert len(session.exec(select(Agent)).all()) == 3
        assert session.exec(select(Role)).one().purpose == "Write better code."


def test_team_cap_is_enforced(engine):
    data = copy.deepcopy(SEED)
    data["agents"] = [{"name": f"Extra{i}", "role": "Engineer", "team": "Alpha"} for i in range(4)]
    with Session(engine) as session, pytest.raises(SeedError, match="capped at 5"):
        seed(session, data)


def test_roles_with_ungoverned_tools_are_rejected(engine):
    data = copy.deepcopy(SEED)
    data["roles"][0]["allowed_tools"] = ["Read", "Bash"]
    with Session(engine) as session, pytest.raises(SeedError, match="Bash"):
        seed(session, data)


class RecordingWorker:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.started: list[int] = []

    def run(self, task_id: int) -> None:
        self.started.append(task_id)
        self.release.wait(timeout=5)


def test_dispatcher_respects_the_running_agent_cap(engine, ids):
    with Session(engine) as session:
        board = Board(session)
        for agent in (ids.ada, ids.bo):
            task = board.create_task(team_id=ids.alpha, title="t", created_by="owner")
            board.assign(task.id, agent, actor="owner")
            board.transition(task.id, S.READY, actor="owner")
        session.commit()

    worker = RecordingWorker()
    dispatcher = Dispatcher(engine, worker, max_running=1, poll_interval=0.01)  # type: ignore[arg-type]
    assert dispatcher.tick() == 1
    assert dispatcher.tick() == 0  # at capacity
    worker.release.set()
    dispatcher.wait_idle()
    assert dispatcher.tick() == 1
    dispatcher.wait_idle()
    assert sorted(worker.started) == [1, 2]
