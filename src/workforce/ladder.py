"""What happens when a task fails, cheapest remedy first. All of it is decided by code.

    1. Hand it to someone who may change the files, if that was the problem.
    2. Try once more, telling the agent what went wrong.
    3. Try once more on a larger model.
    4. Ask the Lead how to go about it. The question climbs the chain of command as any
       other does: the Lead answers or passes it to the Captain, who answers or passes it
       to the owner. The answer comes back down and the task has one more try.
    5. Only then is the task blocked and a person told.

Waiting for an answer, a package or a run is not a failure and never comes here.
"""

from dataclasses import dataclass

from sqlmodel import Session

from workforce.models import Agent, Task, pk
from workforce.routing import RoutingError, route


@dataclass(frozen=True)
class Step:
    """What to do with a failed task. ``assignee`` is set when it moves to someone else."""

    retry: bool
    note: str = ""
    assignee: Agent | None = None
    ask_up: bool = False  # take it up the chain of command instead of retrying


GIVE_UP = Step(retry=False)
ASK_UP = Step(retry=False, note="Asked up the chain how to go about it", ask_up=True)


def bigger(model: str, ladder: tuple[str, ...]) -> str:
    """The next model up from ``model``; the same one if there is none or it is not listed."""
    if model not in ladder or model == ladder[-1]:
        return model
    return ladder[ladder.index(model) + 1]


def model_for(task: Task, model: str, ladder: tuple[str, ...], retries: int) -> str:
    """The model a task runs on: one step up once the plain retries are used."""
    return bigger(model, ladder) if task.attempts > retries else model


def next_step(
    session: Session,
    task: Task,
    *,
    outside: list[str],
    model: str,
    ladder: tuple[str, ...],
    retries: int,
) -> Step:
    """Decide the next rung for a task that has just failed. Changes nothing itself."""
    moved = _someone_who_may(session, task, outside)
    if moved is not None:
        return Step(True, "Handed to someone who may change the files it needs", moved)
    if task.attempts < retries:
        return Step(True, "Trying again with what went wrong")
    if task.attempts == retries and bigger(model, ladder) != model:
        return Step(True, f"Trying again on a larger model ({bigger(model, ladder)})")
    return GIVE_UP if task.asked_up else ASK_UP


def _someone_who_may(session: Session, task: Task, outside: list[str]) -> Agent | None:
    """A teammate who may change what this assignee could not, if it has not moved before."""
    # Without the task's own list of files there is no telling whether the files it
    # strayed into were ever part of the job, so it stays where it is.
    if not outside or not task.files or task.rerouted:
        return None
    files = list(dict.fromkeys([*task.files, *outside]))
    try:
        parts = route(session, task.team_id, files)
    except RoutingError:
        return None
    if len(parts) != 1 or pk(parts[0].agent) == task.assignee_id:
        return None
    return parts[0].agent
