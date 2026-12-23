"""Deleting for good: a former agent, or a retired team with everything it did.

Removing an agent or retiring a team keeps its history. Deleting it takes that history
too: its tasks, runs, questions, notes and mistakes. Two things are kept on purpose:

- Drills the Coach wrote from a deleted agent's mistakes stay in the fitness test, since
  others learn from them. They simply no longer point at the mistake.
- Work a deleted agent did for a team that still exists stays on that team's board,
  shown as nobody's.

Deleting is only offered for what is already out of the office: an agent removed from
its team, or a retired team. A name deleted here is remembered in the office file, so
re-seeding does not bring it back.
"""

from collections.abc import Iterable

from sqlalchemy import delete, update
from sqlmodel import Session, col, select

from workforce.board.service import BoardError, NotFoundError
from workforce.memory import MemoryStore
from workforce.models import (
    Activity,
    Agent,
    AgentKind,
    Brief,
    ChatMessage,
    CoachDrill,
    DrillResult,
    EngagementRule,
    Highlight,
    Incident,
    Notification,
    PackageRequest,
    Question,
    Retraining,
    RunJob,
    Task,
    TaskEvent,
    Team,
    TeamReview,
    Transcript,
    pk,
)
from workforce.staffing import Overlay
from workforce.teams import key_of


def former_agents(session: Session) -> list[Agent]:
    """Agents taken off their team, who could be deleted for good."""
    return list(
        session.exec(
            select(Agent)
            .where(col(Agent.team_id).is_(None), Agent.kind == AgentKind.WORKER)
            .order_by(col(Agent.name))
        )
    )


def delete_agent(
    session: Session, overlay: Overlay, agent_id: int, memory: MemoryStore | None = None
) -> str:
    """Delete a former agent for good. Returns its name."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"Agent {agent_id} does not exist")
    if agent.team_id is not None or agent.kind is not AgentKind.WORKER:
        raise BoardError(
            f"{agent.name} is still on a team. Remove them from it first; only then can "
            "they be deleted for good."
        )
    name = agent.name
    _purge(session, agent_ids={agent_id}, task_ids=set(), brief_ids=set(), team_ids=set())
    overlay.drop("agents", name)
    overlay.drop("agent_models", name)
    overlay.add("deleted_agents", {"name": name})
    if memory is not None:
        memory.forget("agents", name)
    return name


def delete_team(
    session: Session, overlay: Overlay, team_id: int, memory: MemoryStore | None = None
) -> tuple[str, int]:
    """Delete a retired team, its members and all it did. Returns its name and how many
    agents went with it."""
    team = session.get(Team, team_id)
    if team is None:
        raise NotFoundError(f"Team {team_id} does not exist")
    if not team.retired:
        raise BoardError(f"{team.name} is still in the office. Retire it first.")
    members = list(session.exec(select(Agent).where(Agent.team_id == team_id)))
    names = [member.name for member in members]
    shown, key = team.name, key_of(team)
    _purge_team(session, team, members)
    for table in ("teams", "retired", "renamed"):
        overlay.drop(table, key)
    for name in names:
        overlay.drop("agents", name)
        overlay.drop("agent_models", name)
        overlay.drop("removed_agents", name)
        overlay.add("deleted_agents", {"name": name})
    overlay.add("deleted_teams", {"name": key})
    if memory is not None:
        memory.forget("teams", shown)
        for name in names:
            memory.forget("agents", name)
    return shown, len(names)


def apply_deletions(session: Session, overlay: Overlay) -> None:
    """After a re-seed: delete again whatever the seed file brought back."""
    data = overlay.read()
    for row in data.get("deleted_teams", []):
        team = next((t for t in session.exec(select(Team)) if key_of(t) == row["name"]), None)
        if team is not None:
            members = list(session.exec(select(Agent).where(Agent.team_id == team.id)))
            _purge_team(session, team, members)
    for row in data.get("deleted_agents", []):
        agent = session.exec(select(Agent).where(Agent.name == row["name"])).first()
        if agent is not None:
            _purge(session, agent_ids={pk(agent)}, task_ids=set(), brief_ids=set(), team_ids=set())


def _purge_team(session: Session, team: Team, members: list[Agent]) -> None:
    tasks = session.exec(select(Task.id).where(Task.team_id == team.id)).all()
    briefs = session.exec(select(Brief.id).where(Brief.team_id == team.id)).all()
    _purge(
        session,
        agent_ids={pk(member) for member in members},
        task_ids={task for task in tasks if task is not None},
        brief_ids={brief for brief in briefs if brief is not None},
        team_ids={pk(team)},
    )


def _purge(
    session: Session,
    *,
    agent_ids: set[int],
    task_ids: set[int],
    brief_ids: set[int],
    team_ids: set[int],
) -> None:
    """Delete the rows, children before parents, as the database's links require."""
    if any(session.get(Activity, agent) for agent in agent_ids):
        raise BoardError("Someone in it is working right now; try again when they have stopped")
    run = session.execute  # deletes and updates; reading goes through session.exec

    # Questions: every chain that touches what goes, from its first question to its last.
    touching = session.exec(
        select(Question).where(
            col(Question.asker_id).in_(agent_ids)
            | col(Question.recipient_id).in_(agent_ids)
            | col(Question.task_id).in_(task_ids)
            | col(Question.brief_id).in_(brief_ids)
        )
    ).all()
    questions = _whole_chains(session, touching)
    if questions:
        run(delete(PackageRequest).where(col(PackageRequest.question_id).in_(questions)))
        run(delete(Notification).where(col(Notification.question_id).in_(questions)))
        run(update(RunJob).where(col(RunJob.question_id).in_(questions)).values(question_id=None))

    # Tasks of a deleted team, and everything hanging off them.
    if task_ids:
        run(delete(TaskEvent).where(col(TaskEvent.task_id).in_(task_ids)))
        run(delete(PackageRequest).where(col(PackageRequest.task_id).in_(task_ids)))
        run(
            update(PackageRequest)
            .where(col(PackageRequest.install_task_id).in_(task_ids))
            .values(install_task_id=None)
        )
        run(update(Incident).where(col(Incident.task_id).in_(task_ids)).values(task_id=None))
        run(delete(RunJob).where(col(RunJob.task_id).in_(task_ids)))
    run(
        delete(RunJob).where(
            col(RunJob.agent_id).in_(agent_ids) | col(RunJob.team_id).in_(team_ids)
        )
    )
    _delete_questions(session, questions)
    if task_ids:
        run(delete(Task).where(col(Task.id).in_(task_ids)))
    # Work a deleted agent did for a team that stays is kept, as nobody's.
    run(update(Task).where(col(Task.assignee_id).in_(agent_ids)).values(assignee_id=None))
    if brief_ids:
        run(delete(Brief).where(col(Brief.id).in_(brief_ids)))

    # What the agents did and got wrong. A drill written from a mistake stays.
    incidents = session.exec(select(Incident.id).where(col(Incident.agent_id).in_(agent_ids))).all()
    if incidents:
        run(
            update(CoachDrill)
            .where(col(CoachDrill.incident_id).in_(incidents))
            .values(incident_id=None)
        )
        run(delete(Incident).where(col(Incident.id).in_(incidents)))
    run(delete(Transcript).where(col(Transcript.agent_id).in_(agent_ids)))
    run(delete(DrillResult).where(col(DrillResult.agent_id).in_(agent_ids)))
    run(delete(Retraining).where(col(Retraining.agent_id).in_(agent_ids)))
    run(delete(Activity).where(col(Activity.agent_id).in_(agent_ids)))
    run(
        delete(Highlight).where(
            col(Highlight.agent_id).in_(agent_ids) | col(Highlight.team_id).in_(team_ids)
        )
    )
    run(delete(ChatMessage).where(col(ChatMessage.agent_id).in_(agent_ids)))
    run(delete(TeamReview).where(col(TeamReview.team_id).in_(team_ids)))
    selectors = [f"agent:{agent}" for agent in agent_ids] + [f"team:{team}" for team in team_ids]
    run(
        delete(EngagementRule).where(
            col(EngagementRule.source).in_(selectors) | col(EngagementRule.target).in_(selectors)
        )
    )
    run(delete(Agent).where(col(Agent.id).in_(agent_ids)))
    run(delete(Team).where(col(Team.id).in_(team_ids)))
    session.flush()
    session.expire_all()


def _whole_chains(session: Session, questions: Iterable[Question]) -> set[int]:
    """These questions, and every question each was passed up from or on to."""
    found: set[int] = set()
    for question in questions:
        root = question
        while root.parent_id is not None:
            root = session.get_one(Question, root.parent_id)
        level: list[Question] = [root]
        while level:
            found.update(pk(row) for row in level)
            level = list(
                session.exec(
                    select(Question).where(col(Question.parent_id).in_([pk(row) for row in level]))
                )
            )
    return found


def _delete_questions(session: Session, ids: set[int]) -> None:
    """A question passed up points at the one below it, so the top goes first."""
    remaining = set(ids)
    while remaining:
        parents = set(
            session.exec(
                select(Question.parent_id).where(
                    col(Question.id).in_(remaining), col(Question.parent_id).is_not(None)
                )
            )
        )
        tops = remaining - {parent for parent in parents if parent is not None}
        session.execute(delete(Question).where(col(Question.id).in_(tops)))
        remaining -= tops
