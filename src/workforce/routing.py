"""Who gets a task, decided by code from the files the task will change.

A Lead says which files a task touches and may name who should do it. That name is a
preference. The task goes to someone whose limits cover every file; if nobody's do, it
is split so each person gets the files they may change; if a file is outside everyone's
limits, the plan is refused with the reason. A task can therefore never reach someone
who is not allowed to do it.
"""

from dataclasses import dataclass

from sqlmodel import Session, col, func, select

from workforce import handoffs
from workforce.agents.policy import in_scope
from workforce.board.service import BoardError
from workforce.labels import format_label
from workforce.models import Agent, AgentKind, Project, Role, Task, TaskStatus, Team, pk

_FINISHED = (TaskStatus.DONE, TaskStatus.CANCELLED)


class RoutingError(BoardError):
    """No way to give these files to people who may change them."""


@dataclass(frozen=True)
class Part:
    """One person's share of a task."""

    agent: Agent
    files: tuple[str, ...]


@dataclass(frozen=True)
class _Worker:
    agent: Agent
    role: Role
    label: str
    protected: tuple[str, ...]
    load: int

    def may_change(self, path: str) -> bool:
        return in_scope(path, self.role.write_scope, self.protected)


def route(
    session: Session, team_id: int, files: list[str], preferred: Agent | None = None
) -> list[Part]:
    """Share ``files`` among the team's workers. One part unless the work must be split."""
    workers = _workers(session, team_id)
    wanted = tuple(dict.fromkeys(path.strip().removeprefix("./") for path in files if path.strip()))
    if not workers:
        raise RoutingError("The team has nobody who can take a task")
    by_load = sorted(workers, key=lambda worker: (worker.load, pk(worker.agent)))

    whole = [worker for worker in by_load if all(worker.may_change(path) for path in wanted)]
    if whole:
        chosen = next((w for w in whole if preferred and w.agent.id == preferred.id), whole[0])
        return [Part(chosen.agent, wanted)]

    shares: dict[int, list[str]] = {}
    nobody = []
    for path in wanted:
        able = [worker for worker in by_load if worker.may_change(path)]
        if not able:
            nobody.append(path)
            continue
        # Keep to people already holding a share, so the work is split as little as possible.
        holder = next((worker for worker in able if pk(worker.agent) in shares), able[0])
        shares.setdefault(pk(holder.agent), []).append(path)
    if nobody:
        limits = "; ".join(
            f"{worker.label} may change {', '.join(worker.role.write_scope) or 'nothing'}"
            for worker in workers
        )
        raise RoutingError(
            f"Nobody on the team may change {', '.join(nobody)}. {limits}. Plan around "
            "that, or ask for the limits to be widened."
        )
    people = {pk(worker.agent): worker.agent for worker in workers}
    return [Part(people[agent_id], tuple(paths)) for agent_id, paths in shares.items()]


def describe_limits(session: Session, team_id: int) -> dict[int, str]:
    """For the Lead's roster: what each worker may change, in a few words."""
    return {
        pk(worker.agent): ", ".join(worker.role.write_scope) or "nothing"
        for worker in _workers(session, team_id)
    }


def _workers(session: Session, team_id: int) -> list[_Worker]:
    team = session.get_one(Team, team_id)
    allowed = handoffs.lead_gives_to(session, team)  # None: anyone on the team
    project = session.get_one(Project, team.project_id)
    open_tasks = dict(
        session.exec(
            select(Task.assignee_id, func.count())
            .where(Task.team_id == team_id, col(Task.status).not_in(_FINISHED))
            .group_by(col(Task.assignee_id))
        ).all()
    )
    found = (
        select(Agent, Role)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .where(Agent.team_id == team_id, Agent.kind == AgentKind.WORKER)
        .order_by(col(Agent.id))
    )
    return [
        _Worker(
            agent,
            role,
            format_label(agent, role),
            # Nobody is routed a file only the owner changes.
            (
                *(() if role.config_editor else tuple(project.protected)),
                *project.owner_only,
            ),
            open_tasks.get(agent.id, 0),
        )
        for agent, role in session.exec(found)
        if not role.can_review  # reviewers only review
        and (allowed is None or role.name in allowed)  # whom the Lead gives tasks to
    ]
