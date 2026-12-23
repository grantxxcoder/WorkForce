"""The scorecard: three numbers that say whether the workforce is earning its keep.

1. First-time pass rate: of the changes merged, how many went through without a failed
   try, a send-back or a retry.
2. Cost per merged change: everything the agents spent, divided by what was merged.
3. What needed the owner: questions, sign-offs and stuck tasks that reached him, and how
   long each waited for him.

All of it is worked out by code from records the workforce keeps anyway: no tokens, and
any past week can be worked out again, so nothing is stored.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from workforce.chain import ChainOfCommand
from workforce.models import Agent, Question, Task, TaskEvent, Team, Transcript
from workforce.workflows.execution import LADDER

_STUCK = "I have tried this task"  # how a question from the ladder begins; see prompts
_WAITING = "Waiting for"  # a task paused for an answer, a package or a run: not stuck
_RUNGS = (  # the ladder's own words, in the order it climbs
    ("handed_on", "Handed to someone"),
    ("retried", "Trying again with what went wrong"),
    ("bigger_model", "Trying again on a larger model"),
    ("asked_up", "Asked up the chain"),
)


@dataclass
class _Scope:
    """Whose work is counted: one person's teams and agents (None is the host's)."""

    teams: dict[int, str]
    agents: dict[int, int | None]  # agent -> team (None: Captain, Architect and the like)
    person_id: int | None = None  # whose workspace; runs it paid for count as its spend


@dataclass
class _Tally:
    merged: int = 0
    first_time: int = 0
    spend: float = 0.0

    def view(self) -> dict[str, Any]:
        return {
            "merged": self.merged,
            "first_time": self.first_time,
            "pass_rate": _share(self.first_time, self.merged),
            "spend_usd": round(self.spend, 4),
            "cost_per_merge_usd": round(self.spend / self.merged, 4) if self.merged else None,
        }


@dataclass
class _Week:
    start: datetime
    end: datetime
    tally: _Tally = field(default_factory=_Tally)
    teams: dict[str, _Tally] = field(default_factory=dict)
    needed_you: Counter[str] = field(default_factory=Counter)
    waits: list[float] = field(default_factory=list)  # minutes, for what he has settled
    ladder: Counter[str] = field(default_factory=Counter)

    def holds(self, when: datetime) -> bool:
        return self.start <= when < self.end


def scorecard(
    session: Session,
    *,
    person_id: int | None = None,
    weeks: int = 8,
    timezone: str = "Europe/London",
    now: datetime | None = None,
) -> dict[str, Any]:
    """The last ``weeks`` weeks, Monday to Sunday, newest first. The first is this week."""
    now = _utc(now or datetime.now(UTC))
    scope = _scope(session, person_id)
    span = [_Week(start, end) for start, end in _weeks(now, max(1, min(weeks, 52)), timezone)]
    count = _Count(session, scope, span)
    count.merges_and_waits()
    count.spend()
    count.questions()
    return {
        "weeks": [_view(week, now, timezone) for week in span],
        "teams": sorted(scope.teams.values()),
    }


# ---------------------------------------------------------------- the counting
class _Count:
    def __init__(self, session: Session, scope: _Scope, span: list[_Week]) -> None:
        self._session = session
        self._scope = scope
        self._span = span
        self._oldest = span[-1].start

    def week_of(self, when: datetime | None) -> _Week | None:
        if when is None:
            return None
        when = _utc(when)
        return next((week for week in self._span if week.holds(when)), None)

    def merges_and_waits(self) -> None:
        """Merges, sign-offs, stuck tasks and the ladder, from each task's history."""
        events = self._session.exec(
            select(TaskEvent)
            .where(col(TaskEvent.created_at) >= self._oldest)
            .order_by(col(TaskEvent.task_id), col(TaskEvent.id))
        )
        by_task: dict[int, list[TaskEvent]] = {}
        for event in events:
            by_task.setdefault(event.task_id, []).append(event)
        tasks = self._session.exec(select(Task).where(col(Task.id).in_(list(by_task))))
        for task in tasks:
            if task.id is not None and task.team_id in self._scope.teams:
                self._merge(task, by_task[task.id])
                self._owner_items(by_task[task.id])

    def _merge(self, task: Task, recent: list[TaskEvent]) -> None:
        if task.step_of is not None:
            return  # a step of a flow is part of its work's change, not a change of its own
        done = next((event for event in recent if _moved_to(event, "done")), None)
        week = self.week_of(done.created_at if done else None)
        if week is None:
            return
        # Everything that ever happened to it, not only what falls in these weeks.
        history = self._session.exec(select(TaskEvent).where(TaskEvent.task_id == task.id))
        clean = (
            task.attempts == 0
            and not task.rerouted
            and not task.asked_up
            and task.review_rounds == 0
            and not any(event.kind in ("feedback", "retry") for event in history)
        )
        name = self._scope.teams[task.team_id]
        for tally in (week.tally, week.teams.setdefault(name, _Tally())):
            tally.merged += 1
            tally.first_time += int(clean)

    def _owner_items(self, recent: list[TaskEvent]) -> None:
        """Sign-offs and stuck tasks wait on the owner until the task moves again."""
        moves = [event for event in recent if event.kind == "status"]
        for index, event in enumerate(moves):
            week = self.week_of(event.created_at)
            if week is None:
                continue
            if event.actor == LADDER:
                words = _detail(event)
                rung = next((key for key, said in _RUNGS if words.startswith(said)), None)
                if rung:
                    week.ladder[rung] += 1
            if _moved_to(event, "awaiting_signoff"):
                week.needed_you["signoffs"] += 1
            elif _moved_to(event, "blocked") and _reaches_owner(event):
                week.needed_you["blocked"] += 1
            else:
                continue
            if index + 1 < len(moves):
                week.waits.append(_minutes(event.created_at, moves[index + 1].created_at))

    def spend(self) -> None:
        runs = self._session.exec(
            select(Transcript.agent_id, Transcript.cost_usd, Transcript.created_at).where(
                col(Transcript.created_at) >= self._oldest,
                Transcript.charged_to == self._scope.person_id,  # what this workspace paid
            )
        )
        for agent_id, cost, when in runs:
            week = self.week_of(when)
            if week is None:
                continue
            week.tally.spend += cost
            team = self._scope.agents.get(agent_id)
            if team is not None:
                week.teams.setdefault(self._scope.teams[team], _Tally()).spend += cost

    def questions(self) -> None:
        """Questions that reached the owner, and how the ladder's own questions ended."""
        chain = ChainOfCommand(self._session)
        rows = self._session.exec(select(Question).where(col(Question.created_at) >= self._oldest))
        for question in rows:
            week = self.week_of(question.created_at)
            if week is None or chain.subject_of(question).asker_id not in self._scope.agents:
                continue
            if question.recipient_id is None:
                week.needed_you["questions"] += 1
                if question.answered_at is not None:
                    week.waits.append(_minutes(question.created_at, question.answered_at))
            if question.parent_id is None and question.text.startswith(_STUCK):
                reached = chain.tip_of(question).recipient_id is None
                week.ladder["reached_you" if reached else "settled_below_you"] += 1


# ---------------------------------------------------------------- helpers
def _scope(session: Session, person_id: int | None) -> _Scope:
    teams = {
        pk: team.name
        for team in session.exec(select(Team).where(Team.person_id == person_id))
        if (pk := team.id) is not None
    }
    agents: dict[int, int | None] = {}
    for agent in session.exec(select(Agent)):
        if agent.id is None:
            continue
        if agent.team_id is not None and agent.team_id in teams:
            agents[agent.id] = agent.team_id
        elif agent.team_id is None and agent.person_id == person_id:
            agents[agent.id] = None
    return _Scope(teams, agents, person_id)


def _weeks(now: datetime, count: int, timezone: str) -> list[tuple[datetime, datetime]]:
    """Monday 00:00 to the next Monday 00:00 in the owner's time zone, stored as UTC."""
    zone = ZoneInfo(timezone)
    local = now.astimezone(zone)
    monday = local.date() - timedelta(days=local.weekday())
    starts = [monday - timedelta(weeks=back) for back in range(count + 1)]

    def utc(day: date) -> datetime:
        return _utc(datetime(day.year, day.month, day.day, tzinfo=zone))

    return [(utc(starts[i]), utc(starts[i - 1]) if i else utc(monday + timedelta(weeks=1)))
            for i in range(count)]  # fmt: skip


def _view(week: _Week, now: datetime, timezone: str) -> dict[str, Any]:
    local = week.start.astimezone(ZoneInfo(timezone))
    needed = sum(week.needed_you.values())
    return {
        "week_of": local.date().isoformat(),
        "so_far": week.start <= now < week.end,
        **week.tally.view(),
        "needed_you": needed,
        "needed_you_by_kind": {
            kind: week.needed_you.get(kind, 0) for kind in ("questions", "signoffs", "blocked")
        },
        "median_wait_minutes": round(median(week.waits)) if week.waits else None,
        "ladder": {key: week.ladder.get(key, 0) for key, _ in _RUNGS}
        | {key: week.ladder.get(key, 0) for key in ("settled_below_you", "reached_you")},
        "teams": [{"team": name, **tally.view()} for name, tally in sorted(week.teams.items())],
    }


def _moved_to(event: TaskEvent, status: str) -> bool:
    return event.kind == "status" and f"-> {status}" in event.detail.split(":", 1)[0]


def _detail(event: TaskEvent) -> str:
    """What was said when the task moved, without the "a -> b: " in front."""
    return event.detail.split(": ", 1)[1] if ": " in event.detail else ""


def _reaches_owner(event: TaskEvent) -> bool:
    """A task blocked for good, not one waiting on an answer or asked up the chain."""
    words = _detail(event)
    return not words.startswith(_WAITING) and not words.startswith("Asked up the chain")


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def _minutes(start: datetime, end: datetime) -> float:
    return max(0.0, (_utc(end) - _utc(start)).total_seconds() / 60)


def _utc(when: datetime) -> datetime:
    """Every time here in UTC with its zone attached; one without a zone is taken as UTC."""
    return when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)


# ---------------------------------------------------------------- for the chat
def report(card: dict[str, Any]) -> str:
    """This week against last week, in a few lines."""
    this, last = card["weeks"][0], card["weeks"][1] if len(card["weeks"]) > 1 else None

    def passed(week: dict[str, Any]) -> str:
        if not week["merged"]:
            return "nothing merged"
        return f"{week['first_time']} of {week['merged']} ({week['pass_rate']:.0%})"

    def cost(week: dict[str, Any]) -> str:
        each = week["cost_per_merge_usd"]
        return f"${each:.2f}" if each is not None else f"no merges (spent ${week['spend_usd']:.2f})"

    def you(week: dict[str, Any]) -> str:
        kinds = week["needed_you_by_kind"]
        wait = week["median_wait_minutes"]
        waited = f", median wait {_duration(wait)}" if wait is not None else ""
        return (
            f"{week['needed_you']} ({kinds['questions']} questions, {kinds['signoffs']} "
            f"sign-offs, {kinds['blocked']} stuck{waited})"
        )

    def versus(text: str, before: str) -> str:
        return f"{text}  |  last week {before}" if last else text

    lines = [
        f"Scorecard, week of {this['week_of']}{' (so far)' if this['so_far'] else ''}",
        versus(f"First-time pass: {passed(this)}", passed(last) if last else ""),
        versus(f"Cost per merged change: {cost(this)}", cost(last) if last else ""),
        versus(f"Needed you: {you(this)}", str(last["needed_you"]) if last else ""),
    ]
    rungs = this["ladder"]
    climbed = [
        f"{rungs[key]} {words}"
        for key, words in (
            ("handed_on", "handed on"),
            ("retried", "retried"),
            ("bigger_model", "on a bigger model"),
            ("asked_up", "asked up the chain"),
        )
        if rungs[key]
    ]
    if climbed:
        below = rungs["settled_below_you"]
        lines.append(f"Failures: {', '.join(climbed)}; {below} settled without you")
    for team in this["teams"]:
        lines.append(
            f"- {team['team']}: {passed(team)}, {cost(team)}"
            if team["merged"]
            else f"- {team['team']}: nothing merged, ${team['spend_usd']:.2f} spent"
        )
    return "\n".join(lines)


def _duration(minutes: float) -> str:
    if minutes < 60:
        return f"{minutes:.0f} min"
    if minutes < 60 * 24:
        return f"{minutes / 60:.1f} h"
    return f"{minutes / 60 / 24:.1f} d"
