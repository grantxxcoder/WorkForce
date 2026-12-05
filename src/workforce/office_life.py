"""What makes the office feel alive: time of day, weather, room levels, meetings, urgency
and the wall of fame. Added on top of the plain office state."""

import logging
import time
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlmodel import Session, col, select

from workforce.models import (
    Activity,
    Agent,
    AgentKind,
    Brief,
    Directive,
    PlanStatus,
    Retraining,
    RetrainingStatus,
    Task,
    TaskStatus,
)

log = logging.getLogger(__name__)
LEVEL_AT = (0, 2, 5, 10, 20)  # tasks signed off to reach levels 1 to 5
_FAME_SIZE = 5
_TOPIC_CHARS = 60
_PLANNING = (PlanStatus.OPEN, PlanStatus.CLARIFYING)
_FINISHED = (TaskStatus.DONE, TaskStatus.CANCELLED)
_CALM = {"kind": "clear", "cloud": 0.15, "temperature": None, "live": False}
# World Meteorological Organization weather codes, as Open-Meteo reports them.
_WMO = (
    ((95, 96, 99), "storm"),
    ((71, 73, 75, 77, 85, 86), "snow"),
    ((51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82), "rain"),
    ((45, 48), "fog"),
    ((2, 3), "cloudy"),
)


def level_for(done: int) -> int:
    return sum(done >= needed for needed in LEVEL_AT)


class Weather:
    """The current weather at one place, from Open-Meteo, refreshed every quarter hour.

    Any failure is quiet: the office simply shows a clear sky.
    """

    def __init__(
        self,
        http: httpx.Client | None,
        latitude: float,
        longitude: float,
        *,
        url: str = "https://api.open-meteo.com/v1/forecast",
        fresh_seconds: float = 900,
    ) -> None:
        self._http, self._url, self._fresh = http, url, fresh_seconds
        self._place: dict[str, str | float] = {"latitude": latitude, "longitude": longitude}
        self._known: dict[str, Any] = dict(_CALM)
        self._checked = float("-inf")

    def now(self) -> dict[str, Any]:
        if self._http is None or time.monotonic() - self._checked < self._fresh:
            return self._known
        self._checked = time.monotonic()
        try:
            params = {**self._place, "current": "weather_code,cloud_cover,temperature_2m"}
            response = self._http.get(self._url, params=params, timeout=6)
            response.raise_for_status()
            current = response.json()["current"]
            code = int(current["weather_code"])
            kind = next((name for codes, name in _WMO if code in codes), "clear")
            self._known = {
                "kind": kind,
                "cloud": round(float(current.get("cloud_cover", 0)) / 100, 2),
                "temperature": current.get("temperature_2m"),
                "live": True,
            }
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            log.info("Weather could not be fetched; showing a clear sky", exc_info=True)
        return self._known


def add_life(
    session: Session,
    state: dict[str, Any],
    *,
    timezone: str,
    weather: Weather | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo(timezone))
    state["clock"] = {
        "hour": round(local.hour + local.minute / 60, 2),
        "month": local.month,
        "day": local.day,
    }
    state["weather"] = weather.now() if weather else dict(_CALM)
    state["fame"] = _fame(session, local)

    done = _done_by_team(session)
    urgent = _urgent_teams(session)
    passed = len(
        session.exec(
            select(Retraining.id).where(Retraining.status == RetrainingStatus.PASSED)
        ).all()
    )
    topics = _meeting_topics(session)
    for room in state["rooms"]:
        if room["id"] == "captain":
            count, alarm = sum(done.values()), _urgent_requests(session)
        elif isinstance(room["id"], int):
            count, alarm = done.get(room["id"], 0), room["id"] in urgent
        else:
            count, alarm = passed, False  # the Training Room levels up on drills passed
        room["done"], room["level"], room["urgent"] = count, level_for(count), alarm
        for agent in room["agents"]:
            in_meeting = topics.get(agent["id"])
            if agent["kind"] == AgentKind.CAPTAIN and topics:
                in_meeting = next(iter(topics.values()))
            agent["meeting"] = in_meeting
    return state


def _done_by_team(session: Session) -> dict[int, int]:
    counts: dict[int, int] = {}
    for team_id in session.exec(select(Task.team_id).where(Task.status == TaskStatus.DONE)):
        counts[team_id] = counts.get(team_id, 0) + 1
    return counts


def _urgent_teams(session: Session) -> set[int]:
    tasks = select(Task.team_id).where(
        col(Task.urgent).is_(True), col(Task.status).not_in(_FINISHED)
    )
    briefs = select(Brief.team_id).where(
        col(Brief.urgent).is_(True), col(Brief.status).in_(_PLANNING)
    )
    return {*session.exec(tasks), *session.exec(briefs)}


def _urgent_requests(session: Session) -> bool:
    waiting = select(Directive.id).where(
        col(Directive.urgent).is_(True), col(Directive.status).in_(_PLANNING)
    )
    return session.exec(waiting).first() is not None or bool(_urgent_teams(session))


def _meeting_topics(session: Session) -> dict[int, str]:
    """Team Leads who are working through a brief right now: they meet the Captain."""
    topics: dict[int, str] = {}
    leads = {a.id for a in session.exec(select(Agent).where(Agent.kind == AgentKind.LEAD))}
    for activity in session.exec(select(Activity)):
        kind, _, number = activity.about.partition(":")
        if kind == "brief" and number.isdigit() and activity.agent_id in leads:
            brief = session.get(Brief, int(number))
            if brief is not None:
                topics[activity.agent_id] = " ".join(brief.text.split())[:_TOPIC_CHARS]
    return topics


def _fame(session: Session, local: datetime) -> list[dict[str, Any]]:
    """Who has had the most work signed off this month."""
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    since = month_start.astimezone(UTC)
    counts: dict[int, int] = {}
    finished = select(Task.assignee_id).where(
        Task.status == TaskStatus.DONE, col(Task.updated_at) >= since
    )
    for agent_id in session.exec(finished):
        if agent_id is not None:
            counts[agent_id] = counts.get(agent_id, 0) + 1
    best = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:_FAME_SIZE]
    return [
        {"id": agent_id, "name": session.get_one(Agent, agent_id).name, "done": done}
        for agent_id, done in best
    ]
