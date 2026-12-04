"""Starts work when the board has some. Polls the database only; never a model."""

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from sqlalchemy import Engine

from workforce.board.service import Board
from workforce.db import session_scope
from workforce.worker import TaskWorker

log = logging.getLogger(__name__)

DISPATCHER_ACTOR = "dispatcher"


class Dispatcher:
    def __init__(
        self, engine: Engine, worker: TaskWorker, *, max_running: int, poll_interval: float
    ) -> None:
        self._engine = engine
        self._worker = worker
        self._max_running = max_running
        self._poll_interval = poll_interval
        self._pool = ThreadPoolExecutor(max_workers=max_running, thread_name_prefix="agent")
        self._running: set[Future[None]] = set()

    def run_forever(self, stop: threading.Event) -> None:
        with session_scope(self._engine) as session:
            released = Board(session).release_interrupted(actor=DISPATCHER_ACTOR)
        if released:
            log.warning("Blocked %d task(s) left in progress by a previous run", released)
        while not stop.is_set():
            self.tick()
            stop.wait(self._poll_interval)
        self._pool.shutdown(wait=True)

    def tick(self) -> int:
        """Start as many ready tasks as capacity allows. Returns how many were started."""
        self._running = {future for future in self._running if not future.done()}
        started = 0
        while len(self._running) < self._max_running:
            with session_scope(self._engine) as session:
                task = Board(session).claim_next_ready(actor=DISPATCHER_ACTOR)
            if task is None or task.id is None:
                break
            log.info("Starting task %s: %s", task.id, task.title)
            self._running.add(self._pool.submit(self._worker.run, task.id))
            started += 1
        return started

    def wait_idle(self) -> None:
        for future in list(self._running):
            future.result()
