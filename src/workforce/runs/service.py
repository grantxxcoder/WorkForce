"""The life of a run: asked for, sized, queued, measured, and reported back."""

import shlex
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlmodel import Session, col, select

from workforce import machine
from workforce.board.service import BoardError, NotFoundError
from workforce.chain import ChainOfCommand
from workforce.labels import agent_label
from workforce.models import (
    Agent,
    Project,
    Question,
    QuestionStatus,
    RunJob,
    RunStatus,
    Task,
    TaskStatus,
    Team,
    pk,
    utcnow,
)
from workforce.runs import scheduler
from workforce.sandbox.client import ARGS, Checks
from workforce.sandbox.server import MAX_SECONDS, RunResult

FACTORY = "The factory"
MAX_REFUSALS = 3  # after this many, the agent must stop asking and take it to its Lead
_DEFAULT_MEMORY_GB = 2.0
_UNFINISHED = (RunStatus.QUEUED, RunStatus.RUNNING)
_CLOSED = (TaskStatus.DONE, TaskStatus.CANCELLED)
_RECENT = 6
_MAX_ARGS_CHARS = 400


class RunError(BoardError):
    """A run that cannot be asked for; the text says why."""


_FINISHED = (RunStatus.DONE, RunStatus.STOPPED)


def _earlier(session: Session, key: str) -> list[RunJob]:
    """Runs of the same thing before this one. Stopped ones are kept: they are what says
    the work needs more time than it was given."""
    query = select(RunJob).where(RunJob.key == key, col(RunJob.status).in_(_FINISHED))
    return list(session.exec(query.order_by(col(RunJob.id))))


def _allowed(session: Session) -> machine.Allowance:
    return machine.allowed(session)


def submit_check(session: Session, checks: Checks, cwd: Path, name: str) -> RunJob:
    """Queue one of a project's checks for an agent who is waiting for the result."""
    assert checks.project_id is not None
    allowed, key = _allowed(session), f"{checks.project_id}:{name}"
    # With nothing to go by, the limit is the one checks have always had.
    guess = scheduler.estimate(
        _earlier(session, key),
        checks.timeout_seconds // 2,
        min(_DEFAULT_MEMORY_GB, allowed.memory_gb),
    )
    job = RunJob(
        project_id=checks.project_id,
        team_id=checks.team_id,
        agent_id=checks.agent_id,
        kind="check",
        name=name,
        key=key,
        command=checks.commands[name],
        cwd=str(cwd),
        links=checks.links,
        size=scheduler.QUICK,  # an agent is waiting: checks always take the quick lane
        estimate_seconds=guess.seconds,
        guessed=guess.guessed,
        limit_seconds=scheduler.limit_for(guess.seconds, checks.timeout_seconds),
        cores=1,
        memory_gb=min(guess.memory_gb, allowed.memory_gb),
    )
    session.add(job)
    session.flush()
    return job


def experiment_command(commands: dict[str, str], name: str, args: str) -> str:
    """The owner's command for ``name`` with the agent's arguments safely put in."""
    template = commands.get(name)
    if template is None:
        known = ", ".join(sorted(commands)) or "none"
        raise RunError(f"this project has nothing called {name!r} to run. It has: {known}")
    if len(args) > _MAX_ARGS_CHARS:
        raise RunError(f"the arguments are longer than {_MAX_ARGS_CHARS} characters")
    try:
        words = shlex.split(args)
    except ValueError as exc:
        raise RunError(f"the arguments cannot be read: {exc}") from exc
    if ARGS not in template:
        if words:
            raise RunError(f"{name!r} takes no arguments")
        return template
    return template.replace(ARGS, shlex.join(words))


def refusals(session: Session, task_id: int) -> int:
    query = select(RunJob).where(RunJob.task_id == task_id, RunJob.status == RunStatus.REFUSED)
    return len(session.exec(query).all())


def request_experiment(
    session: Session,
    agent: Agent,
    task: Task,
    *,
    branch: str,
    name: str,
    args: str,
    minutes: int,
    cores: int,
    memory_gb: float,
    reason: str,
    checks: Checks,
) -> RunJob:
    """Size an agent's run and queue it, or refuse it and say why.

    Either way the task waits on a question the factory itself answers: with the result
    when the run finishes, or at once with the reason it cannot be run here.
    """
    project_id = task.project_id
    box, allowed = machine.profile(), _allowed(session)
    problem, command = None, ""
    try:
        command = experiment_command(checks.commands, name, args)
    except RunError as exc:
        problem = str(exc)
    key = f"{project_id}:{name}:{(shlex.split(args) or [''])[0] if not problem else ''}"
    stated = scheduler.Estimate(max(1, minutes) * 60, max(0.25, memory_gb), guessed=True)
    guess = scheduler.estimate(_earlier(session, key), stated.seconds, stated.memory_gb)
    # Earlier runs correct the time; the agent's own figure for memory is kept if higher.
    memory = max(guess.memory_gb, stated.memory_gb)
    size = scheduler.size_of(guess.seconds)
    problem = problem or scheduler.why_it_cannot_fit(
        seconds=guess.seconds,
        cores=cores,
        memory_gb=memory,
        quick=size == scheduler.QUICK,
        machine=box,
        allowed=allowed,
    )
    asked = f"RUN REQUEST: {name} {args}".strip() + f"\nWhy: {reason}"
    question = Question(
        asker_id=pk(agent), text=asked, task_id=task.id, status=QuestionStatus.ON_HOLD
    )
    session.add(question)
    session.flush()
    job = RunJob(
        project_id=project_id,
        team_id=task.team_id,
        agent_id=agent.id,
        task_id=task.id,
        question_id=question.id,
        kind="experiment",
        name=name,
        key=key,
        command=command,
        branch=branch,
        links=checks.links,
        reason=reason,
        size=size,
        estimate_seconds=guess.seconds,
        guessed=guess.guessed,
        limit_seconds=scheduler.limit_for(guess.seconds, MAX_SECONDS),
        cores=max(1, cores),
        memory_gb=memory,
        urgent=task.urgent,
    )
    if problem:
        job.status, job.detail, job.finished_at = RunStatus.REFUSED, problem, utcnow()
    session.add(job)
    session.flush()
    if problem:
        again = refusals(session, pk(task))
        advice = (
            "Ask for a smaller run that fits: fewer steps, less data, a smaller model."
            if again < MAX_REFUSALS
            else "This is the last refusal. Do not ask for another run. If a smaller run "
            'cannot give a meaningful result, set status to "question" and tell your Lead '
            "exactly what the experiment needs and why nothing smaller will do."
        )
        limits = machine.limits_for_agents(box, allowed.share, machine.walls(session))
        refusal = f"Not run: {problem}. {advice}\n{limits}"
        ChainOfCommand(session).answer(pk(question), refusal, answered_by=FACTORY)
    return job


def started(session: Session, job: RunJob, cwd: Path) -> None:
    job.status, job.cwd, job.started_at = RunStatus.RUNNING, str(cwd), utcnow()
    session.add(job)


def finished(session: Session, job: RunJob, result: RunResult, *, kept: str = "") -> None:
    """Record what a run did and, for an experiment, hand the result to its task."""
    stopped = result.timed_out or result.over_memory
    job.status = RunStatus.STOPPED if stopped else RunStatus.DONE
    job.exit_code, job.output = result.exit_code, result.output
    job.seconds, job.peak_memory_gb = result.seconds, result.peak_memory_gb
    job.finished_at, job.kept = utcnow(), kept
    if result.timed_out and job.limit_seconds < 2 * job.estimate_seconds:
        job.detail = (
            f"stopped at {_span(job.limit_seconds)}, the longest a check may run here. It "
            "cannot finish in that, so it has to be made faster, or the limit raised with "
            "WORKFORCE_CHECK_TIMEOUT_SECONDS. Nobody below the owner can change that."
        )
    elif result.timed_out:
        job.detail = f"stopped at its limit of {_span(job.limit_seconds)}, twice its estimate"
    elif result.over_memory:
        job.detail = f"stopped: it used more than its {job.memory_gb:g} GB of memory"
    session.add(job)
    _report_back(session, job)


def failed(session: Session, job: RunJob, why: str) -> None:
    """The run could not be carried out at all (the sandbox was unreachable, say)."""
    job.status, job.detail, job.finished_at = RunStatus.STOPPED, why[:500], utcnow()
    session.add(job)
    _report_back(session, job)


def result_text(job: RunJob) -> str:
    """What the agent who asked is told."""
    used = f"{_span(round(job.seconds))}, peak memory {job.peak_memory_gb:g} GB"
    if job.status is RunStatus.STOPPED:
        head = f"Run {job.id} ({job.name}) did not finish: {job.detail}. It ran for {used}."
        if job.kept:
            head += (
                " Whatever it had written is kept: ask for the same run again with a new "
                "estimate and it continues in the same folder."
            )
    else:
        verdict = "passed" if job.exit_code == 0 else f"failed (exit code {job.exit_code})"
        head = f"Run {job.id} ({job.name}) {verdict} in {used}."
    return f"{head}\nThe end of its output:\n{job.output}".strip()


def _report_back(session: Session, job: RunJob) -> None:
    if job.question_id is None:
        return
    question = session.get_one(Question, job.question_id)
    if question.status is not QuestionStatus.ANSWERED:
        ChainOfCommand(session).answer(pk(question), result_text(job), answered_by=FACTORY)


def get(session: Session, job_id: int) -> RunJob:
    job = session.get(RunJob, job_id)
    if job is None:
        raise NotFoundError(f"Run {job_id} does not exist")
    return job


def cancel(session: Session, job_id: int) -> RunJob:
    """Take a waiting run out of the queue. A run already going is left to finish."""
    job = get(session, job_id)
    if job.status is not RunStatus.QUEUED:
        raise RunError(f"Run {job_id} is {job.status.value}; only a waiting run can be cancelled")
    job.status, job.detail, job.finished_at = (
        RunStatus.CANCELLED,
        "cancelled by the owner",
        utcnow(),
    )
    session.add(job)
    if job.question_id is not None:
        text = f"Run {job.id} ({job.name}) was cancelled by the owner before it started."
        ChainOfCommand(session).answer(job.question_id, text, answered_by=FACTORY)
    return job


def move_first(session: Session, job_id: int) -> RunJob:
    """The owner's override: this waiting run goes before every other."""
    job = get(session, job_id)
    if job.status is not RunStatus.QUEUED:
        raise RunError(f"Run {job_id} is {job.status.value}; only a waiting run can be moved")
    highest = max((other.priority for other in waiting(session)), default=0)
    job.priority = highest + 1
    session.add(job)
    return job


def waiting(session: Session) -> list[RunJob]:
    return scheduler.in_order(session.exec(select(RunJob).where(RunJob.status == RunStatus.QUEUED)))


def running(session: Session) -> list[RunJob]:
    query = select(RunJob).where(RunJob.status == RunStatus.RUNNING)
    return list(session.exec(query.order_by(col(RunJob.id))))


def interrupted(session: Session) -> int:
    """Runs left going by a worker that stopped: they are reported as stopped."""
    left = running(session)
    for job in left:
        failed(session, job, "the worker was restarted while it ran")
    return len(left)


def spent_folders(session: Session) -> list[RunJob]:
    """Stopped runs whose kept folder is no longer needed: the task is over."""
    kept = session.exec(select(RunJob).where(RunJob.kept != "")).all()
    over = []
    for job in kept:
        task = session.get(Task, job.task_id) if job.task_id else None
        if task is None or task.status in _CLOSED:
            over.append(job)
    return over


def kept_for(session: Session, job: RunJob) -> RunJob | None:
    """An earlier stopped run of the same thing for the same task, whose folder to reuse."""
    if job.task_id is None:
        return None
    query = select(RunJob).where(
        RunJob.task_id == job.task_id, RunJob.key == job.key, RunJob.kept != ""
    )
    return session.exec(query.order_by(col(RunJob.id).desc())).first()


def _span(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def _line(session: Session, job: RunJob) -> str:
    who = agent_label(session, job.agent_id) if job.agent_id else "nobody"
    need = f"{job.cores} core{'s' if job.cores != 1 else ''}, {job.memory_gb:g} GB"
    guess = " (best guess)" if job.guessed else ""
    if job.status is RunStatus.RUNNING and job.started_at:
        gone = (utcnow() - _aware(job.started_at)).total_seconds()
        when = f"running {_span(gone)} of about {_span(job.estimate_seconds)}{guess}"
    elif job.status is RunStatus.QUEUED:
        when = f"waiting, about {_span(job.estimate_seconds)}{guess}"
    else:
        when = f"{job.status.value} after {_span(job.seconds)}"
        when += f": {job.detail}" if job.detail else ""
    flag = " URGENT" if job.urgent else ""
    return f"#{job.id} {job.name} [{job.size}{flag}] for {who}: {when}; {need}"


def report(session: Session) -> str:
    """The queue as the owner reads it."""
    box, allowed = machine.profile(), _allowed(session)
    going, queue = running(session), waiting(session)
    cores = sum(job.cores for job in going)
    memory = sum(job.memory_gb for job in going)
    lines = [
        f"In use: {cores} of {allowed.cores} cores, {memory:g} of {allowed.memory_gb:g} GB "
        f"({allowed.share:.0%} of a machine with {box.cores} cores and {box.memory_gb:g} GB)."
    ]
    lines += [_line(session, job) for job in [*going, *queue]] or ["Nothing is running or waiting."]
    recent = session.exec(
        select(RunJob)
        .where(col(RunJob.status).not_in(_UNFINISHED), RunJob.kind == "experiment")
        .order_by(col(RunJob.id).desc())
        .limit(_RECENT)
    ).all()
    if recent:
        lines += ["", "Latest experiments:", *(_line(session, job) for job in recent)]
    return "\n".join(lines)


def _aware(moment: Any) -> Any:
    return moment if moment.tzinfo else moment.replace(tzinfo=utcnow().tzinfo)


def factory_state(session: Session) -> dict[str, Any]:
    """Everything the office's factory draws."""
    box, allowed = machine.profile(), _allowed(session)
    going, queue = running(session), waiting(session)
    cores = sum(job.cores for job in going)
    memory = sum(job.memory_gb for job in going)
    now = utcnow()
    oldest = min((_aware(job.created_at) for job in queue), default=now)
    waited = (now - oldest).total_seconds()
    load = max(cores / allowed.cores, memory / allowed.memory_gb if allowed.memory_gb else 0)
    since = now - timedelta(minutes=10)
    recent = session.exec(
        select(RunJob)
        .where(col(RunJob.status).not_in(_UNFINISHED), col(RunJob.finished_at) >= since)
        .order_by(col(RunJob.id).desc())
        .limit(_RECENT)
    ).all()
    teams = {team.id: team.name for team in session.exec(select(Team))}
    projects = {project.id: project.name for project in session.exec(select(Project))}

    def view(job: RunJob) -> dict[str, Any]:
        gone = (now - _aware(job.started_at)).total_seconds() if job.started_at else 0.0
        if job.status is not RunStatus.RUNNING:
            gone = job.seconds
        return {
            "id": job.id,
            "name": job.name,
            "kind": job.kind,
            "size": job.size,
            "status": job.status.value,
            "team_id": job.team_id,
            "team": teams.get(job.team_id, ""),
            "project": projects.get(job.project_id, ""),
            "agent_id": job.agent_id,
            "agent": agent_label(session, job.agent_id) if job.agent_id else "",
            "task_id": job.task_id,
            "reason": job.reason,
            "urgent": job.urgent,
            "cores": job.cores,
            "memory_gb": job.memory_gb,
            "estimate_seconds": job.estimate_seconds,
            "limit_seconds": job.limit_seconds,
            "guessed": job.guessed,
            "elapsed_seconds": round(gone, 1),
            "peak_memory_gb": job.peak_memory_gb,
            "exit_code": job.exit_code,
            "detail": job.detail,
        }

    return {
        "machine": {
            "cores": box.cores,
            "memory_gb": box.memory_gb,
            "gpu": box.gpu,
            "share": allowed.share,
            "allowed_cores": allowed.cores,
            "allowed_memory_gb": allowed.memory_gb,
        },
        "used": {"cores": cores, "memory_gb": round(memory, 2)},
        "load": round(min(1.0, load), 2),
        "longest_wait_seconds": round(waited),
        # Overworked: everything allowed is in use and something has been waiting a while.
        "overloaded": bool(queue) and load >= 0.99 and waited > 60,
        "running": [view(job) for job in going],
        "queued": [view(job) for job in queue],
        "recent": [view(job) for job in recent],
    }
