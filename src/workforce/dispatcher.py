"""Starts work when there is some. Polls the database only; never a model."""

import logging
import threading
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Protocol

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.board.service import Board
from workforce.db import session_scope
from workforce.labels import agent_label
from workforce.models import Agent, Team
from workforce.workflows.base import Job

log = logging.getLogger(__name__)

DISPATCHER_ACTOR = "dispatcher"


class Workflow(Protocol):
    def pending(self, session: Session) -> list[Job]:
        """Jobs this workflow could start right now."""
        ...


class Dispatcher:
    """Runs pending jobs, at most ``max_running`` at once and one per agent.

    ``workflows`` are consulted in order, so list the most urgent first.
    """

    def __init__(
        self,
        engine: Engine,
        workflows: Sequence[Workflow],
        *,
        max_running: int,
        poll_interval: float,
    ) -> None:
        self._engine = engine
        self._workflows = workflows
        self._max_running = max_running
        self._poll_interval = poll_interval
        self._pool = ThreadPoolExecutor(max_workers=max_running, thread_name_prefix="agent")
        self._running: dict[Future[None], Job] = {}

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
        """Start as many pending jobs as capacity allows. Returns how many were started."""
        self._running = {f: job for f, job in self._running.items() if not f.done()}
        with session_scope(self._engine) as session:
            pending = [job for workflow in self._workflows for job in workflow.pending(session)]
            paused = set(
                session.exec(
                    select(Agent.id)
                    .join(Team, col(Team.id) == col(Agent.team_id))
                    .where(col(Team.paused).is_(True))
                )
            )
        started = 0
        for job in pending:
            if len(self._running) >= self._max_running:
                break
            if job.agent_id in paused:
                continue  # the owner paused this agent's team
            active = self._running.values()
            if any(job.key == other.key for other in active):
                continue
            if job.agent_id is not None and any(job.agent_id == o.agent_id for o in active):
                continue  # that agent is busy; one job per agent at a time
            with session_scope(self._engine) as session:
                who = agent_label(session, job.agent_id) if job.agent_id else "system"
            log.info("Starting %s by %s", job.key, who)
            self._running[self._pool.submit(job.run)] = job
            started += 1
        return started

    def wait_idle(self) -> None:
        for future in list(self._running):
            future.result()
