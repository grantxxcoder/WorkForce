"""Workspaces: the host's separate set-ups, each on its own Claude key.

The host's first workspace is the office as it has always been: his Captain, his teams,
the login the office was set up with. Any other workspace (say "Personal", on his own
API key) has its own Captain, teams, budget caps, scorecard, floor in the office and
Discord channel. Roles, drills and lessons are shared by all of them.

A workspace is kept as a person who never signs in (``Person.workspace``), so everything
that already keeps one person's work apart from another's keeps workspaces apart too.
The host switches between them; nobody else sees them.

Keys are never stored here: a workspace names one, and the key itself lives in the
host's own workforce.env as ``WORKFORCE_CLAUDE_KEY_<NAME>``.
"""

import os
import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from workforce import people, staffing
from workforce.board.service import BoardError, NotFoundError
from workforce.config import get_settings
from workforce.models import Agent, DrillResult, Person, Team, Transcript, pk

KEY_PREFIX = "WORKFORCE_CLAUDE_KEY_"
_CREDENTIAL = re.compile(r"[A-Z][A-Z0-9_]{0,30}")
MAX_NAME = 30


class KeyMissingError(BoardError):
    """A workspace names a key that workforce.env does not have."""


def everyone(session: Session) -> list[Person]:
    """The host's own workspace first, then the others in the order they were made."""
    host = people.host(session)
    others = session.exec(
        select(Person).where(col(Person.workspace).is_(True)).order_by(col(Person.id))
    )
    return [host, *others]


def get(session: Session, workspace_id: int | None) -> Person:
    """A workspace by id; None is the host's own. Someone the host added is their own
    workspace too, so the same counts work for them."""
    if workspace_id is None:
        return people.host(session)
    found = session.get(Person, workspace_id)
    if found is None:
        raise NotFoundError(f"There is no workspace {workspace_id}")
    return found


def owner_id(person: Person) -> int | None:
    """How a workspace is recorded on teams and agents: None for the host's own."""
    return None if person.host else person.id


def shown_name(session: Session, person: Person) -> str:
    """What a workspace is called. The host's is his company's name, or "Main"."""
    if person.workspace:
        return person.name
    return person.company or get_settings().company_name or "Main"


def create(
    session: Session,
    overlay: staffing.Overlay,
    *,
    name: str,
    credential: str,
    monthly_cap_usd: float = 0.0,
    daily_cap_usd: float = 0.0,
    discord_channel: int = 0,
    captain_name: str = "",
    personality: str = "",
    team_name: str = "",
    template_id: int | None = None,
    project_id: int | None = None,
) -> tuple[Person, Agent, Team | None]:
    """A new workspace with its own Captain and, if asked for, a first team."""
    wanted = " ".join(name.split())
    if not wanted or len(wanted) > MAX_NAME:
        raise BoardError(f"Give the workspace a name of up to {MAX_NAME} characters.")
    if wanted.lower() in {p.name.lower() for p in session.exec(select(Person))}:
        raise BoardError(f"There is already a workspace or person called {wanted}.")
    key = _credential(credential)
    if not key:
        raise BoardError(
            "A new workspace needs a key of its own: give the name it has in workforce.env, "
            f"such as PERSONAL for {KEY_PREFIX}PERSONAL."
        )
    problems = staffing.joining_problems(
        session,
        captain_name=captain_name,
        team_name=team_name,
        template_id=template_id if team_name else None,
        project_id=project_id if team_name else None,
    )
    if problems:
        raise BoardError(" ".join(problems.values()))
    _check_caps(monthly_cap_usd, daily_cap_usd)
    person = Person(
        name=wanted,
        workspace=True,
        company=wanted,  # its own district in the office
        credential=key,
        monthly_cap_usd=monthly_cap_usd,
        daily_cap_usd=daily_cap_usd,
        discord_channel=discord_channel,
    )
    session.add(person)
    session.flush()
    captain = staffing.give_captain(
        session, overlay, person, name=captain_name, personality=personality
    )
    team = None
    if team_name and template_id is not None and project_id is not None:
        [team] = staffing.copy_team(
            session, overlay, template_id=template_id, count=1,
            project_id=project_id, name=team_name, person=person,
        )  # fmt: skip
    return person, captain, team


def update(
    session: Session,
    workspace_id: int | None,
    *,
    credential: str | None = None,
    monthly_cap_usd: float | None = None,
    daily_cap_usd: float | None = None,
    discord_channel: int | None = None,
) -> Person:
    """Change a workspace's key, caps or channel. The host's own keeps its login."""
    person = get(session, workspace_id)
    if credential is not None:
        if person.host and credential.strip():
            raise BoardError("The main workspace runs on the login the office was set up with.")
        if person.workspace:
            key = _credential(credential)
            if not key:
                raise BoardError("A workspace other than the main one needs a key of its own.")
            person.credential = key
    _check_caps(
        person.monthly_cap_usd if monthly_cap_usd is None else monthly_cap_usd,
        person.daily_cap_usd if daily_cap_usd is None else daily_cap_usd,
    )
    if monthly_cap_usd is not None:
        person.monthly_cap_usd = monthly_cap_usd
    if daily_cap_usd is not None:
        person.daily_cap_usd = daily_cap_usd
    if discord_channel is not None:
        person.discord_channel = discord_channel
    session.add(person)
    return person


def rename(session: Session, overlay: staffing.Overlay, workspace_id: int | None, name: str) -> str:
    """Give a workspace a new name. The main one's name is its company's. Returns it."""
    wanted = " ".join(name.split())
    if not wanted or len(wanted) > MAX_NAME:
        raise BoardError(f"Give the workspace a name of up to {MAX_NAME} characters.")
    person = get(session, workspace_id)
    others = [p for p in session.exec(select(Person)) if p.id != person.id]
    taken = {p.name.lower() for p in others} | {
        shown_name(session, p).lower() for p in everyone(session) if p.id != person.id
    }
    if wanted.lower() in taken:
        raise BoardError(f"There is already a workspace or person called {wanted}.")
    if person.host:
        person.company = wanted  # the main workspace is called after its company
    else:
        old = person.name
        person.name = person.company = wanted
        overlay.rename_person(old, wanted)  # a re-seed still finds its Captain and teams
    session.add(person)
    return wanted


def describe(session: Session, person_id: int | None) -> dict[str, Any]:
    """How the office and the chat name the workspace something belongs to."""
    person = get(session, person_id)
    return {"id": owner_id(person), "name": shown_name(session, person), "main": person.host}


# ---------------------------------------------------------------- keys
def key_present(person: Person) -> bool:
    return not person.credential or bool(os.environ.get(KEY_PREFIX + person.credential))


def environment(person: Person) -> dict[str, str]:
    """What an agent run in this workspace is given, so it runs on the right key.

    Never falls back to another key: a workspace without its key does not run at all."""
    if not person.credential:
        return {}
    key = os.environ.get(KEY_PREFIX + person.credential, "")
    if not key:
        raise KeyMissingError(
            f"The workspace {person.name} runs on {KEY_PREFIX}{person.credential}, which is "
            "not in workforce.env. Add it there and restart; until then it does no work."
        )
    return {"ANTHROPIC_API_KEY": key}


def environment_for(session: Session, agent: Agent) -> dict[str, str]:
    return environment(people.owner_of(session, agent))


# ---------------------------------------------------------------- spending and caps
def agent_ids(session: Session, person: Person) -> set[int]:
    """Every agent in a workspace: its teams' members and its teamless agents."""
    mine = owner_id(person)
    teams = {pk(t) for t in session.exec(select(Team).where(Team.person_id == mine))}
    return {
        pk(agent)
        for agent in session.exec(select(Agent))
        if (agent.team_id in teams) or (agent.team_id is None and agent.person_id == mine)
    }


def spent(session: Session, person: Person, since: datetime) -> float:
    """What a workspace has paid for since then: runs on its key, and its agents' drills."""
    agents = agent_ids(session, person)
    runs = session.exec(
        select(Transcript.cost_usd).where(
            Transcript.charged_to == owner_id(person), col(Transcript.created_at) >= since
        )
    )
    drills = session.exec(
        select(DrillResult.cost_usd).where(
            col(DrillResult.agent_id).in_(agents), col(DrillResult.created_at) >= since
        )
    )
    return float(sum(runs)) + float(sum(drills))


def monthly_cap(person: Person) -> float:
    if person.monthly_cap_usd:
        return person.monthly_cap_usd
    return get_settings().monthly_cap_usd if person.host else 0.0


def periods(now: datetime | None = None, timezone: str = "") -> tuple[datetime, datetime]:
    """When today and this month began, in the owner's time zone, as UTC."""
    zone = ZoneInfo(timezone or get_settings().timezone)
    local = (now or datetime.now(UTC)).astimezone(zone)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return day.astimezone(UTC), day.replace(day=1).astimezone(UTC)


def held(session: Session, person: Person, now: datetime | None = None) -> str:
    """Why this workspace may start no new work, or "" if it may."""
    if not key_present(person):
        return f"its key {KEY_PREFIX}{person.credential} is not in workforce.env"
    today, month = periods(now)
    if person.daily_cap_usd and spent(session, person, today) >= person.daily_cap_usd:
        return f"it has spent its daily cap of ${person.daily_cap_usd:.2f}"
    cap = monthly_cap(person)
    if cap and spent(session, person, month) >= cap:
        return f"it has spent its monthly cap of ${cap:.2f}"
    return ""


def held_agents(session: Session, now: datetime | None = None) -> dict[int, str]:
    """Agents that may start nothing new, with why: their workspace is held."""
    stopped: dict[int, str] = {}
    for person in everyone(session):
        why = held(session, person, now)
        if why:
            for agent in agent_ids(session, person):
                stopped[agent] = f"{shown_name(session, person)}: {why}"
    return stopped


def listing(session: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    """Each workspace with its key, caps and what it has spent. Never the key itself."""
    today, month = periods(now)
    rows = []
    for person in everyone(session):
        rows.append(
            {
                "id": owner_id(person),
                "name": shown_name(session, person),
                "main": person.host,
                "credential": person.credential,
                "key_present": key_present(person),
                "monthly_cap_usd": monthly_cap(person),
                "daily_cap_usd": person.daily_cap_usd,
                "spent_today_usd": round(spent(session, person, today), 4),
                "spent_month_usd": round(spent(session, person, month), 4),
                "discord_channel": str(person.discord_channel or ""),
                "held": held(session, person, now),
                "teams": len(
                    session.exec(
                        select(Team.id).where(
                            Team.person_id == owner_id(person), col(Team.retired).is_(False)
                        )
                    ).all()
                ),
            }
        )
    return rows


def _credential(name: str) -> str:
    key = name.strip().upper().removeprefix(KEY_PREFIX)
    if key and not _CREDENTIAL.fullmatch(key):
        raise BoardError(
            "A key's name is capital letters, digits and underscores, such as PERSONAL."
        )
    return key


def _check_caps(monthly: float, daily: float) -> None:
    if monthly < 0 or daily < 0:
        raise BoardError("A cap cannot be less than nothing.")
    if monthly and daily and daily > monthly:
        raise BoardError("The daily cap is more than the monthly cap.")
