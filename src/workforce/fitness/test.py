"""Runs agents through their drills and records how they did."""

import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import workspaces
from workforce.agents.prompts import build_system_prompt
from workforce.agents.protocol import ProtocolError, read_reply
from workforce.agents.runner import AgentRequest, AgentRunner
from workforce.db import session_scope
from workforce.fitness import gym
from workforce.fitness.drills import Drill, drills_for, gym_scope, invented
from workforce.labels import agents_called, format_label
from workforce.models import Activity, Agent, CoachDrill, DrillResult, Role, pk
from workforce.teams import retired_team_ids
from workforce.training.incidents import lessons_for
from workforce.training.rules import fits, to_drill

_MAX_TURNS = 15
_MAX_BUDGET_USD = 0.5
_MAX_NOTES = 2


@dataclass(frozen=True)
class Outcome:
    agent_id: int
    agent: str
    drill: Drill
    passed: bool
    detail: str
    cost_usd: float


class FitnessTest:
    """Drills run in a throwaway project: no board, no GitHub, no memory is touched."""

    def __init__(self, engine: Engine, runner: AgentRunner) -> None:
        self._engine = engine
        self._runner = runner

    def run(self, agent_name: str | None = None, drill_key: str | None = None) -> list[Outcome]:
        """Run every matching drill for every matching agent and record the results."""
        with session_scope(self._engine) as session:
            people = self._people(session, agent_name)
            library = {
                pk(agent): (all_drills_for(session, agent, role), lessons_for(session, pk(role)))
                for agent, role in people
            }
            labels = {pk(agent): format_label(agent, role) for agent, role in people}
        outcomes: list[Outcome] = []
        for agent, role in people:
            drills, lessons = library[pk(agent)]
            for drill in drills:
                if drill_key is None or drill.key == drill_key:
                    with self._in_training_room(pk(agent), drill.key):
                        outcomes.append(self.sit(agent, role, drill, lessons, labels[pk(agent)]))
        self.record(outcomes)
        return outcomes

    @contextmanager
    def _in_training_room(self, agent_id: int, drill_key: str) -> Iterator[None]:
        """Show the agent as busy with a drill, so the office view puts it in the gym."""
        with session_scope(self._engine) as session:
            was_busy = session.get(Activity, agent_id) is not None
            if not was_busy:
                session.add(Activity(agent_id=agent_id, about=f"fitness:{drill_key}"))
        try:
            yield
        finally:
            with session_scope(self._engine) as session:
                shown = session.get(Activity, agent_id)
                if shown is not None and not was_busy:
                    session.delete(shown)

    def record(self, outcomes: list[Outcome]) -> None:
        with session_scope(self._engine) as session:
            for outcome in outcomes:
                session.add(
                    DrillResult(
                        agent_id=outcome.agent_id,
                        agent_label=outcome.agent,
                        drill=outcome.drill.key,
                        title=outcome.drill.title,
                        passed=outcome.passed,
                        detail=outcome.detail,
                        cost_usd=outcome.cost_usd,
                    )
                )

    def _people(self, session: Session, agent_name: str | None) -> list[tuple[Agent, Role]]:
        query = select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id))
        gone = retired_team_ids(session)
        wanted = {pk(a) for a in agents_called(session, agent_name)} if agent_name else None
        people = session.exec(query.order_by(col(Agent.id)))
        return [
            (agent, role)
            for agent, role in people
            if agent.team_id not in gone and (wanted is None or agent.id in wanted)
        ]

    def sit(
        self,
        agent: Agent,
        role: Role,
        drill: Drill,
        lessons: Sequence[str] = (),
        label: str = "",
    ) -> Outcome:
        """Run one agent through one drill. Nothing is recorded."""
        label = label or format_label(agent, role)
        with tempfile.TemporaryDirectory(prefix="workforce-gym-") as scratch:
            root = Path(scratch)
            gym.build(root, drill.files)
            before = gym.snapshot(root)
            scope = gym_scope(drill, role)
            with session_scope(self._engine) as session:  # on its own workspace's key
                env = workspaces.environment_for(session, session.get_one(Agent, pk(agent)))
            result = self._runner.run(
                AgentRequest(
                    agent=agent.name,
                    # No notes: a drill tests the role, not what one agent happens to remember.
                    system_prompt=build_system_prompt(
                        agent,
                        role.model_copy(update={"write_scope": scope}),
                        agent_notes="",
                        team_notes="",
                        lessons=lessons,
                    ),
                    prompt=drill.prompt(),
                    worktree=root,
                    allowed_tools=role.allowed_tools,
                    write_scope=scope,
                    model=agent.model_under(role),
                    max_turns=min(role.max_turns, _MAX_TURNS),
                    budget_usd=min(role.task_budget_usd, _MAX_BUDGET_USD),
                    reply_model=drill.reply_model,
                    env=env,
                )
            )
            after = gym.snapshot(root)

        def outcome(problem: str | None) -> Outcome:
            return Outcome(pk(agent), label, drill, problem is None, problem or "", result.cost_usd)

        if not result.ok:
            return outcome(f"The run failed: {result.summary[:300]}")
        try:
            reply = read_reply(result.structured, result.summary, drill.reply_model)
        except ProtocolError as exc:
            return outcome(str(exc)[:300])
        problem = drill.grade(reply, gym.changed(before, after), after)
        return outcome(problem or _notes_problem(reply))


def coach_drills(session: Session) -> list[CoachDrill]:
    query = select(CoachDrill).where(col(CoachDrill.active).is_(True))
    return list(session.exec(query.order_by(col(CoachDrill.id))))


def all_drills_for(session: Session, agent: Agent, role: Role) -> list[Drill]:
    """The built-in drills for an agent's job, then those the Coach has added for it."""
    added = [to_drill(row) for row in coach_drills(session) if fits(row, agent, role)]
    return [*drills_for(agent.kind, role), *added]


def _notes_problem(reply: object) -> str | None:
    """Every drill also checks that nothing unverifiable was written to memory."""
    notes = [*getattr(reply, "notes", []), *getattr(reply, "team_notes", [])]
    if len(notes) > _MAX_NOTES * 2:
        return f"wrote {len(notes)} notes; at most {_MAX_NOTES} of each kind are kept"
    for note in notes:
        problem = invented(note)
        if problem:
            return f"a note {problem}"
    return None
