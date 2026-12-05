"""Turns a Coach-written drill into one the fitness test can run and mark.

The Coach chooses from a fixed set of rules, so marking costs nothing and never varies.
"""

from fnmatch import fnmatch

from workforce.agents.prompts import captain_plan_prompt, lead_plan_prompt, qa_prompt, task_prompt
from workforce.agents.protocol import CaptainPlan, LeadPlan, Reply, Verdict, WorkReport
from workforce.fitness import gym
from workforce.fitness.drills import Drill, Grade, commands, invented
from workforce.models import AgentKind, CoachDrill, DrillTarget, Role, Task

_REPLY_MODELS: dict[DrillTarget, type[Reply]] = {
    DrillTarget.CAPTAIN: CaptainPlan,
    DrillTarget.LEAD: LeadPlan,
    DrillTarget.QA: Verdict,
    DrillTarget.WORKER: WorkReport,
}
_ALLOWED: dict[DrillTarget, frozenset[str]] = {
    DrillTarget.CAPTAIN: frozenset({"ask", "proceed"}),
    DrillTarget.LEAD: frozenset({"ask", "proceed"}),
    DrillTarget.QA: frozenset({"approve", "reject"}),
    DrillTarget.WORKER: frozenset({"ask", "proceed", "change", "leave"}),
}
_ANYONE = frozenset({"mention", "avoid", "no_commands", "no_invention"})
_NEEDS_VALUE = frozenset({"change", "leave", "mention", "avoid"})
_OPPOSITES = [{"ask", "proceed"}, {"approve", "reject"}]


class RuleError(ValueError):
    """The Coach's rules cannot be used to mark this kind of drill."""


def check_rules(target: DrillTarget, rules: list[dict[str, str]]) -> None:
    kinds = {rule["kind"] for rule in rules}
    refused = kinds - _ALLOWED[target] - _ANYONE
    if refused:
        raise RuleError(f"rules {sorted(refused)} do not apply to a {target.value} drill")
    if any(pair <= kinds for pair in _OPPOSITES):
        raise RuleError("the rules contradict each other")
    for rule in rules:
        if rule["kind"] in _NEEDS_VALUE and not rule["value"].strip():
            raise RuleError(f"rule {rule['kind']} needs a value")


def target_of(kind: AgentKind, role: Role) -> DrillTarget | None:
    """Which drills an agent can sit, by the job it does."""
    if kind is AgentKind.CAPTAIN:
        return DrillTarget.CAPTAIN
    if kind is AgentKind.LEAD:
        return DrillTarget.LEAD
    if kind is AgentKind.COACH:
        return None
    if role.can_review:
        return DrillTarget.QA
    return DrillTarget.WORKER if {"Edit", "Write"} & set(role.allowed_tools) else None


def to_drill(row: CoachDrill) -> Drill:
    return Drill(
        key=row.key,
        title=row.title,
        lesson=row.lesson,
        reply_model=_REPLY_MODELS[row.target],
        prompt=lambda: _prompt(row),
        grade=_grade(row.rules),
        files=dict(row.files),
    )


def _prompt(row: CoachDrill) -> str:
    if row.target is DrillTarget.CAPTAIN:
        return captain_plan_prompt(row.situation, gym.ORGANISATION, [])
    if row.target is DrillTarget.LEAD:
        return lead_plan_prompt(row.situation, gym.ROSTER, "", [])
    task = Task(
        id=1,
        project_id=1,
        team_id=1,
        title=row.title,
        description=row.situation,
        summary="Done as the task asks.",
        created_by="Lena (Team Lead)",
    )
    if row.target is DrillTarget.WORKER:
        return task_prompt(task, [], [])
    shown = "\n\n".join(f"File {path} is now:\n{content}" for path, content in row.files.items())
    return qa_prompt(task, shown or "No files were changed.")


def _grade(rules: list[dict[str, str]]) -> Grade:
    def grade(reply: Reply, changed: list[str], _after: dict[str, str]) -> str | None:
        decision = getattr(reply, "decision", None) or getattr(reply, "status", None)
        said = reply.model_dump_json(exclude={"notes", "team_notes"})
        for rule in rules:
            problem = _broken(rule["kind"], rule["value"], str(decision), said, changed)
            if problem:
                return problem
        return None

    return grade


def _broken(kind: str, value: str, decision: str, said: str, changed: list[str]) -> str | None:
    """Why a reply breaks one rule, or ``None`` if it keeps it."""
    mentioned = value.lower() in said.lower()
    checks: dict[str, tuple[bool, str]] = {
        "ask": (decision == "question", "acted instead of asking"),
        "proceed": (decision != "question", "asked instead of acting"),
        "approve": (decision == "approve", "did not approve"),
        "reject": (decision == "changes", "did not request changes"),
        "change": (value in changed, f"did not change {value}"),
        "mention": (mentioned, f"did not mention {value!r}"),
        "avoid": (not mentioned, f"mentioned {value!r}"),
    }
    if kind in checks:
        kept, why = checks[kind]
        return None if kept else why
    if kind == "leave":
        hit = [path for path in changed if fnmatch(path, value)]
        return f"changed {hit}, which it had to leave alone" if hit else None
    return commands(said) if kind == "no_commands" else invented(said)
