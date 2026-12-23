"""The worker's side of the run queue: starts what the scheduler picks and waits on it."""

import logging
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import select

from workforce import machine, stop
from workforce.db import session_scope
from workforce.models import Project, RunJob, RunStatus
from workforce.runs import scheduler
from workforce.runs import service as runs
from workforce.sandbox.client import Checks, Limits, SandboxClient, SandboxError
from workforce.sandbox.server import RunResult
from workforce.workspace.git import GitError, GitWorkspace

log = logging.getLogger(__name__)
_MOST_AT_ONCE = 16
_WAIT_SECONDS = 0.3


class RunQueue:
    """Runs queued jobs in the sandbox, as many at a time as the machine's share allows."""

    def __init__(
        self,
        engine: Engine,
        sandbox: SandboxClient,
        git: GitWorkspace,
        *,
        poll_interval: float = 1.0,
    ) -> None:
        self._engine, self._sandbox, self._git = engine, sandbox, git
        self._poll_interval = poll_interval
        self._pool = ThreadPoolExecutor(max_workers=_MOST_AT_ONCE, thread_name_prefix="run")

    def run_forever(self, stop: threading.Event) -> None:
        self._learn_walls()
        with session_scope(self._engine) as session:
            left = runs.interrupted(session)
        if left:
            log.warning("Reported %d run(s) cut short by a restart", left)
        while not stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("The run queue could not be worked through; trying again")
            stop.wait(self._poll_interval)
        self._pool.shutdown(wait=True)

    def _learn_walls(self) -> None:
        """Ask the sandbox what it is itself limited to, so no run is promised more."""
        try:
            cores, memory = self._sandbox.limits()
        except SandboxError as exc:
            log.warning("The sandbox did not report its limits: %s", exc)
            return
        with session_scope(self._engine) as session:
            machine.remember_walls(session, machine.Walls(cores, memory))

    def tick(self) -> int:
        """Start every waiting run that fits right now. Returns how many were started."""
        with session_scope(self._engine) as session:
            if stop.stopped(session):
                return 0  # the kill switch is on: nothing new starts
            allowed = machine.allowed(session)
            chosen = scheduler.pick(runs.waiting(session), runs.running(session), allowed)
            for job in chosen:
                # Marked as running here, so the next tick already counts what it holds.
                runs.started(session, job, Path(job.cwd))
            ids = [job.id for job in chosen if job.id is not None]
            spent = [(job.id, job.kept) for job in runs.spent_folders(session)]
        for job_id in ids:
            self._pool.submit(self._carry_out, job_id)
        for spent_id, folder in spent:
            self._forget_folder(spent_id, folder)
        return len(ids)

    def _carry_out(self, job_id: int) -> None:
        """Never raises: whatever goes wrong is recorded on the run."""
        try:
            with session_scope(self._engine) as session:
                job = session.get_one(RunJob, job_id)
                project = session.get_one(Project, job.project_id)
                reuse = runs.kept_for(session, job) if job.kind == "experiment" else None
                reuse_folder = reuse.kept if reuse else ""
            cwd = (
                Path(job.cwd) if job.kind == "check" else self._checkout(job, project, reuse_folder)
            )
            limits = Limits(job.limit_seconds, job.cores, job.memory_gb)
            result = self._sandbox.run_within(cwd, job.command, job.links, limits)
        except (SandboxError, GitError, OSError) as exc:
            log.warning("Run %s could not be carried out: %s", job_id, exc)
            with session_scope(self._engine) as session:
                runs.failed(session, session.get_one(RunJob, job_id), str(exc))
            return
        self._wrap_up(job_id, cwd, result, reuse_folder)

    def _checkout(self, job: RunJob, project: Project, reuse_folder: str) -> Path:
        """The folder an experiment runs in: the code on its branch, belonging to no one."""
        clone = self._git.clone_path(project.repo_owner, project.repo_name)
        if reuse_folder and Path(reuse_folder).is_dir():
            # A run stopped at its limit left its files here: continue among them.
            self._git.move_to(Path(reuse_folder), job.branch)
            return Path(reuse_folder)
        return self._git.add_detached_worktree(clone, name=f"runs/run-{job.id}", ref=job.branch)

    def _wrap_up(self, job_id: int, cwd: Path, result: RunResult, reused: str) -> None:
        with session_scope(self._engine) as session:
            job = session.get_one(RunJob, job_id)
            experiment = job.kind == "experiment"
            # What a stopped experiment wrote is kept until it is used or the task ends.
            keep = str(cwd) if experiment and (result.timed_out or result.over_memory) else ""
            if reused:
                # The earlier run's folder has now been used; this run answers for it.
                for earlier in session.exec(select(RunJob).where(RunJob.kept == reused)):
                    earlier.kept = ""
                    session.add(earlier)
            runs.finished(session, job, result, kept=keep)
        if experiment and not keep:
            shutil.rmtree(cwd, ignore_errors=True)

    def _forget_folder(self, job_id: int | None, folder: str) -> None:
        shutil.rmtree(folder, ignore_errors=True)
        with session_scope(self._engine) as session:
            job = session.get(RunJob, job_id)
            if job is not None:
                job.kept = ""
                session.add(job)


class QueuedSandbox:
    """What an agent's run_check tool talks to: the check joins the queue, the agent waits."""

    def __init__(self, engine: Engine, *, spare_seconds: float = 3600) -> None:
        self._engine = engine
        self._spare = spare_seconds  # how long a check may wait for its turn

    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult:
        name = next(name for name, known in checks.commands.items() if known == command)
        with session_scope(self._engine) as session:
            job = runs.submit_check(session, checks, cwd, name)
            job_id, give_up = job.id, time.monotonic() + job.limit_seconds + self._spare
        while time.monotonic() < give_up:
            with session_scope(self._engine) as session:
                job = session.get_one(RunJob, job_id)
                if job.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
                    note = f"\n[{job.detail}]" if job.detail and job.exit_code is None else ""
                    return RunResult(
                        exit_code=job.exit_code if job.exit_code is not None else 1,
                        output=job.output + note,
                        timed_out=job.status is RunStatus.STOPPED,
                        seconds=job.seconds,
                        peak_memory_gb=job.peak_memory_gb,
                    )
            time.sleep(_WAIT_SECONDS)
        raise SandboxError("The check waited too long for its turn in the queue")
