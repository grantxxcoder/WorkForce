"""How a question travels: who a stuck agent asks, in order, and how you are reached.

A question from someone on a team goes up an ordered list the owner writes:

    The team's Lead  ->  [anyone with a role]  ->  The Captain  ->  You

Each step says which kinds of question it may answer. A question of a kind a step may not
answer skips it: a money question goes past the Lead straight to whoever may decide it.
Who is asked may still pass a question on when they cannot answer it; it then goes to the
next step that may answer it. You are always last, and the list says how you are reached.

The kind of a question is read from its words by code, never guessed by a model, so the
same question always goes the same way. Each workspace has a default list; a team follows
it or has its own, as with ``flow``.
"""

import json
import re
from typing import Any

from sqlmodel import Session, select

from workforce.board.service import BoardError
from workforce.models import Role, Setting, Team

LEAD, ROLE, CAPTAIN, YOU = "lead", "role", "captain", "you"
CORE = {LEAD: "The team's Lead", CAPTAIN: "The Captain", YOU: "You"}
KINDS = {ROLE: "Someone with a role"}
ANYTHING = "anything"
QUESTION_KINDS = {
    "code": "How to build or fix something",
    "design": "Design and architecture",
    "money": "Money: spending, prices, plans",
    "deleting": "Deleting or undoing things",
    "access": "Passwords, keys and access",
    ANYTHING: "Anything",
}
REACH = {
    "message": "A message, within your working hours",
    "urgent": "A message at once, even outside your working hours",
    "inbox": "No message: only in Notifications in the office",
}
# Words that mark a question's kind. A question can be of several kinds; one with none of
# these words is about the work itself (code).
_WORDS = {
    "money": r"\$|£|€|\bcosts?\b|\bbudget|\bpay\b|\bpaid\b|\bprice|\bspend|\bsubscription"
    r"|\bbilling|\binvoice|\bpurchase|\bbuy\b|\bplan tier",
    "deleting": r"\bdelet|\bdrop\b|\bremov|\bwipe|\bforce[- ]push|\birreversib|\brm -rf"
    r"|\btruncat|\bpurge|\brollback|\broll back|\bundo\b",
    "access": r"\bpassword|\btoken|\bsecret|\bapi key|\bcredential|\bpermission|\baccess\b"
    r"|\bssh\b|\blog ?in\b|\bsign ?in\b",
    "design": r"\bdesign|\barchitect|\bapproach|\bstructure|\bschema|\bpattern|\btrade-?off"
    r"|\bwhich library|\bframework",
}
MAX_EXTRA = 4
_MAX_TEXT = 200


def _core(kind: str) -> dict[str, Any]:
    row: dict[str, Any] = {"id": kind, "kind": kind, "role": ""}
    if kind == YOU:
        row["reach"] = "message"
    else:
        row.update({"on": True, "answers": [ANYTHING]})
    return row


DEFAULT_PATH = [_core(LEAD), _core(CAPTAIN), _core(YOU)]


def kinds_of(text: str) -> set[str]:
    """What a question is about, from its words."""
    lowered = text.lower()
    found = {kind for kind, pattern in _WORDS.items() if re.search(pattern, lowered)}
    return found or {"code"}


def may_answer(row: dict[str, Any], kinds: set[str]) -> bool:
    allowed = set(row.get("answers") or [ANYTHING])
    return ANYTHING in allowed or kinds <= allowed


# ------------------------------------------------------------------------ reading


def _key(workspace_id: int | None) -> str:
    return f"asking:{workspace_id if workspace_id is not None else 'main'}"


def workspace_path(session: Session, workspace_id: int | None) -> list[dict[str, Any]]:
    row = session.get(Setting, _key(workspace_id))
    if row is not None:
        try:
            found: list[dict[str, Any]] = json.loads(row.value)
            if found:
                return found
        except ValueError:
            pass
    return [dict(step) for step in DEFAULT_PATH]


def own_path(team: Team) -> list[dict[str, Any]] | None:
    return [dict(step) for step in team.asking] if team.asking else None


def team_path(session: Session, team: Team) -> list[dict[str, Any]]:
    return own_path(team) or workspace_path(session, team.person_id)


def reach(path: list[dict[str, Any]]) -> str:
    return str(next(step for step in path if step["kind"] == YOU).get("reach") or "message")


# ------------------------------------------------------------------------ changing


def clean_path(session: Session, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    roles = {role.name.lower(): role.name for role in session.exec(select(Role))}
    kinds = [str(step.get("kind", "")) for step in rows]
    if kinds.count(YOU) != 1 or kinds[-1] != YOU:
        raise BoardError("You are always the last one a question can reach.")
    for kind in (LEAD, CAPTAIN):
        if kinds.count(kind) > 1:
            raise BoardError(f"{CORE[kind]} is in the list once.")
    if kinds.count(ROLE) > MAX_EXTRA:
        raise BoardError(f"At most {MAX_EXTRA} others besides the Lead and the Captain.")
    clean: list[dict[str, Any]] = []
    taken: set[str] = set(CORE)
    for raw in rows:
        kind = str(raw.get("kind"))
        if kind == YOU:
            step = _core(YOU)
            how = str(raw.get("reach") or "message")
            if how not in REACH:
                raise BoardError(f"You are reached one of these ways: {', '.join(REACH)}.")
            step["reach"] = how
        elif kind in (LEAD, CAPTAIN, ROLE):
            step = _core(kind) if kind != ROLE else {"kind": ROLE, "on": True}
            if kind == ROLE:
                role = roles.get(str(raw.get("role", "")).strip().lower())
                if role is None:
                    raise BoardError(f"There is no role called {raw.get('role')!r}.")
                step.update({"id": _slug(str(raw.get("id") or role), taken), "role": role})
            step["on"] = bool(raw.get("on", True))
            answers = [str(kind) for kind in raw.get("answers") or []]
            unknown = set(answers) - set(QUESTION_KINDS)
            if unknown:
                raise BoardError(f"A question is one of: {', '.join(QUESTION_KINDS)}.")
            if not answers:
                who = step.get("role") or CORE[kind]
                raise BoardError(f"Say which questions {who} may answer.")
            step["answers"] = [ANYTHING] if ANYTHING in answers else sorted(set(answers))
        else:
            raise BoardError(f"A step is one of: {', '.join([*CORE, *KINDS])}.")
        clean.append(step)
    return clean


def set_workspace_path(
    session: Session, workspace_id: int | None, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    clean = clean_path(session, rows)
    session.merge(Setting(key=_key(workspace_id), value=json.dumps(clean)))
    return clean


def set_team_path(session: Session, team_id: int, rows: list[dict[str, Any]] | None) -> Team:
    team = session.get(Team, team_id)
    if team is None:
        raise BoardError(f"Team {team_id} does not exist")
    team.asking = clean_path(session, rows) if rows is not None else []
    session.add(team)
    return team


def describe(session: Session, team: Team) -> dict[str, Any]:
    return {"team": team.name, "id": team.id, "own": own_path(team) is not None,
            "path": team_path(session, team)}  # fmt: skip


def _slug(text: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "step"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    taken.add(name)
    return name
