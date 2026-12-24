"""Rules of engagement: who may contact whom, and what to do first.

The lines agents can contact each other along are the chain of command, and code draws
them: nobody can add to them here yet. What the owner sets is the rule on a line: what
an agent checks before it bothers the one above it, and how many contacts a day are
too many. A rule shapes what the agent is told and what the owner is shown. It never
holds a question back: an agent who is unsure still asks.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlmodel import Session, col, func, select

from workforce import asking, flow, handoffs, intake
from workforce import people as persons
from workforce.board.service import BoardError, NotFoundError
from workforce.chain import ChainOfCommand
from workforce.labels import format_label
from workforce.models import (
    Agent,
    AgentKind,
    EngagementRule,
    Project,
    Question,
    Role,
    Team,
    pk,
    utcnow,
)
from workforce.teams import retired_team_ids

OWNER = "owner"
# What an agent can be told to look at before it asks. The owner ticks these.
CHECKS = {
    "notes": "your own notes",
    "team_notes": "your team's notes",
    "lessons": "the lessons from training",
    "plans": "the project's plans (docs/plans)",
    "code": "the code itself",
    "task": "the task and everything already answered about it",
}
_KINDS = ("agent", "role", "team", "kind")  # most exact first
_MAX_GUIDANCE = 600


@dataclass(frozen=True)
class _Who:
    """One end of a line: an agent with what is needed to match a selector, or the owner."""

    agent: Agent | None
    role: Role | None

    def selectors(self) -> list[str]:
        """Every selector that covers this one, most exact first."""
        if self.agent is None or self.role is None:
            return [OWNER]
        found = [f"agent:{self.agent.id}", f"role:{self.role.name}"]
        if self.agent.team_id is not None:
            found.append(f"team:{self.agent.team_id}")
        return [*found, f"kind:{self.agent.kind.value}"]


def _people(session: Session) -> dict[int, _Who]:
    gone = retired_team_ids(session)
    found = select(Agent, Role).join(Role, col(Role.id) == col(Agent.role_id))
    return {
        pk(agent): _Who(agent, role)
        for agent, role in session.exec(found.order_by(col(Agent.id)))
        if agent.team_id not in gone
    }


def _above(session: Session, agent: Agent) -> Agent | None:
    """Who this agent turns to. ``None`` is the owner."""
    if agent.kind is AgentKind.ARCHITECT:
        return None  # it talks with the owner alone
    chain = ChainOfCommand(session)
    # The first one its team's list sends a question about the work to (see ``asking``).
    steps = chain.steps_for(agent, "")
    return steps[0] if steps is not None else chain.superior_of(agent)


def _best(rules: list[EngagementRule], source: _Who, target: _Who) -> EngagementRule | None:
    """The most exact rule for this pair: the asker's side decides first."""
    matching = _matching(rules, source, target)
    return matching[0] if matching else None


def _matching(rules: list[EngagementRule], source: _Who, target: _Who) -> list[EngagementRule]:
    """Every rule that covers this pair, the one in force first."""
    by_pair = {(rule.source, rule.target): rule for rule in rules}
    return [
        by_pair[(mine, theirs)]
        for mine in source.selectors()
        for theirs in target.selectors()
        if (mine, theirs) in by_pair
    ]


_KINDS_ASKED = ("code", "design", "money", "deleting", "access")


def _first_asked(session: Session, agent: Agent) -> list[tuple[Agent | None, list[str]]]:
    """Whom this agent first asks, for each kind of question its team's list knows: one
    entry per person, with the kinds that go to them. One entry when all go one way."""
    if agent.kind is AgentKind.ARCHITECT:
        return [(None, [])]
    chain = ChainOfCommand(session)
    if chain.steps_for(agent, "") is None:
        return [(chain.superior_of(agent), [])]
    order: list[Agent | None] = []
    kinds: dict[int | None, list[str]] = {}
    for kind in _KINDS_ASKED:
        steps = chain.steps_for(agent, "", {kind}) or [None]
        first = steps[0]
        key = first.id if first is not None else None
        if key not in kinds:
            order.append(first)
            kinds[key] = []
        kinds[key].append(kind)
    if len(order) == 1:
        return [(order[0], [])]
    return [(who, kinds[who.id if who is not None else None]) for who in order]


def guidance_for(session: Session, agent: Agent) -> str:
    """What an agent is told about contacting whoever it would ask first: for each one
    its team's question list sends some kind of question to. "" if no rule is set."""
    people = _people(session)
    me = people.get(pk(agent))
    if me is None:
        return ""
    rules = list(session.exec(select(EngagementRule)))
    owner = _Who(None, None)
    parts = []
    for above, kinds in _first_asked(session, agent):
        target = people.get(pk(above), owner) if above is not None else owner
        rule = _best(rules, me, target)
        if rule is None or not (rule.guidance.strip() or rule.check_first):
            continue
        whom = format_label(above, target.role) if above and target.role else "the owner"
        about = f" (your questions about: {', '.join(kinds)})" if kinds else ""
        first = [CHECKS[key] for key in rule.check_first if key in CHECKS]
        parts.append(
            "\n".join(
                line
                for line in (
                    f"Before you ask {whom} anything{about}:",
                    f"- Look first in: {', '.join(first)}." if first else "",
                    f"- {rule.guidance.strip()}" if rule.guidance.strip() else "",
                )
                if line
            )
        )
    if not parts:
        return ""
    sure = "- If you have looked and are still unsure, ask. Never guess to avoid asking."
    return "\n".join([*parts, sure])


def graph(session: Session) -> dict[str, Any]:
    """Everyone, the lines between them, the rule on each line and how busy it is."""
    people = _people(session)
    rules = list(session.exec(select(EngagementRule)))
    teams = {pk(team): team for team in session.exec(select(Team))}
    projects = {pk(project): project.name for project in session.exec(select(Project))}
    today = _asked_since(session, timedelta(days=1))
    week = _asked_since(session, timedelta(days=7))
    owner = _Who(None, None)

    host = persons.host(session)
    nodes: list[dict[str, Any]] = [
        {"id": OWNER, "label": "You", "role": "Owner", "kind": OWNER, "team": None,
         "project": None, "level": 0, "owner": host.name}
    ]  # fmt: skip
    # Anyone else with a Captain here stands at the top beside the host.
    others = {
        pk(person): person.name
        for person in persons.owners(session)
        if not person.host
        and any(w.agent and w.agent.kind is AgentKind.CAPTAIN and w.agent.person_id == person.id
                for w in people.values())
    }  # fmt: skip
    for person_id, name in others.items():
        nodes.append(
            {"id": f"person:{person_id}", "label": name, "role": "Person", "kind": OWNER,
             "team": None, "project": None, "level": 0, "owner": name}
        )  # fmt: skip
    edges: list[dict[str, Any]] = []
    for who in people.values():
        agent, role = who.agent, who.role
        assert agent is not None and role is not None
        team = teams.get(agent.team_id) if agent.team_id is not None else None
        nodes.append(
            {
                "id": f"agent:{agent.id}",
                "label": format_label(agent, role),
                "role": role.name,
                "kind": agent.kind.value,
                "team": team.name if team else None,
                "project": projects.get(team.project_id) if team else None,
                "level": _LEVELS.get(agent.kind, 2),
                "owner": persons.owner_of(session, agent).name,
            }
        )
        above = _above(session, agent)
        target = people.get(pk(above), owner) if above is not None else owner
        covering = _matching(rules, who, target)
        rule = covering[0] if covering else None
        pair = (agent.id, above.id if above else None)
        edges.append(
            {
                "from": f"agent:{agent.id}",
                "to": f"agent:{above.id}"
                if above
                else f"person:{agent.person_id}"
                if agent.person_id in others
                else OWNER,
                "locked": True,  # the chain of command: drawn by code, not by hand
                "rule": _rule_view(rule),
                # Rules for wider groups that this one overrides: removing the rule in
                # force brings the next one in, so the line keeps a rule.
                "under": [_rule_view(r) for r in covering[1:]],
                "selectors": {"from": who.selectors(), "to": target.selectors()},
                "today": today.get(pair, 0),
                "week": week.get(pair, 0),
                "noisy": bool(rule and rule.per_day and today.get(pair, 0) > rule.per_day),
            }
        )
    return {
        "nodes": nodes,
        "edges": edges,
        "paths": _paths(session),
        "checks": CHECKS,
        "teams": sorted({node["team"] for node in nodes if node["team"]}),
        "projects": sorted({node["project"] for node in nodes if node["project"]}),
    }


def _paths(session: Session) -> dict[str, dict[str, Any]]:
    """Each team's flows, as set on the Flows page, so the drawing shows the same thing."""
    found: dict[str, dict[str, Any]] = {}
    for team in session.exec(select(Team).where(col(Team.retired).is_(False))):
        found[team.name] = {
            "request": intake.team_path(session, team),
            "receiver": intake.receiver(session, team.person_id),
            "receiver_name": _team_name(session, intake.receiver(session, team.person_id)),
            "task": flow.team_path(session, team),
            "question": asking.team_path(session, team),
            "handoffs": handoffs.describe(session, team),
        }
    return found


def _team_name(session: Session, team_id: str | int) -> str:
    team = session.get(Team, team_id) if isinstance(team_id, int) else None
    return team.name if team is not None else ""


_LEVELS = {AgentKind.CAPTAIN: 1, AgentKind.ARCHITECT: 1, AgentKind.LEAD: 2, AgentKind.WORKER: 3}


def _rule_view(rule: EngagementRule | None) -> dict[str, Any] | None:
    if rule is None:
        return None
    return {
        "id": rule.id,
        "source": rule.source,
        "target": rule.target,
        "guidance": rule.guidance,
        "check_first": list(rule.check_first),
        "per_day": rule.per_day,
    }


def _asked_since(session: Session, ago: timedelta) -> dict[tuple[int | None, int | None], int]:
    """How many questions went along each line since then: (asker, asked) -> count."""
    rows = session.exec(
        select(Question.asker_id, Question.recipient_id, func.count())
        .where(Question.created_at >= utcnow() - ago)
        .group_by(col(Question.asker_id), col(Question.recipient_id))
    )
    return {(asker, asked): int(count) for asker, asked, count in rows}


def set_rule(
    session: Session,
    source: str,
    target: str,
    *,
    guidance: str = "",
    check_first: list[str] | None = None,
    per_day: int = 0,
) -> EngagementRule:
    """Set, or replace, the rule for everything ``source`` covers contacting ``target``."""
    for selector in (source, target):
        _check_selector(session, selector)
    unknown = [key for key in check_first or [] if key not in CHECKS]
    if unknown:
        raise BoardError(f"Not something an agent can be told to check: {', '.join(unknown)}")
    if per_day < 0:
        raise BoardError("A day's limit cannot be less than nothing")
    rule = session.exec(
        select(EngagementRule).where(
            EngagementRule.source == source, EngagementRule.target == target
        )
    ).first() or EngagementRule(source=source, target=target)
    rule.guidance = guidance.strip()[:_MAX_GUIDANCE]
    rule.check_first = [key for key in CHECKS if key in (check_first or [])]
    rule.per_day = per_day
    session.add(rule)
    session.flush()
    return rule


def remove_rule(session: Session, rule_id: int) -> EngagementRule:
    rule = session.get(EngagementRule, rule_id)
    if rule is None:
        raise NotFoundError(f"Rule {rule_id} does not exist")
    session.delete(rule)
    return rule


def _check_selector(session: Session, selector: str) -> None:
    if selector == OWNER:
        return
    kind, _, value = selector.partition(":")
    known: bool
    if kind == "agent" and value.isdigit():
        known = session.get(Agent, int(value)) is not None
    elif kind == "team" and value.isdigit():
        known = session.get(Team, int(value)) is not None
    elif kind == "role":
        known = session.exec(select(Role).where(Role.name == value)).first() is not None
    elif kind == "kind":
        known = value in {member.value for member in AgentKind}
    else:
        known = False
    if kind not in _KINDS or not known:
        raise BoardError(f"{selector!r} does not name an agent, a role, a team or a kind of job")
