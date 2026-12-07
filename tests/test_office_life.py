"""The living office: clock, weather, room levels, urgency, meetings and the wall of fame."""

from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from workforce.api.app import create_app
from workforce.board.service import Board
from workforce.models import Activity, Brief, Directive, TaskStatus
from workforce.office import office_state
from workforce.office_life import Weather, add_life, level_for

NOON_IN_JULY = datetime(2026, 7, 14, 11, 30, tzinfo=UTC)  # 12:30 in London, on summer time


def life(session: Session, **options) -> dict:
    options.setdefault("timezone", "Europe/London")
    return add_life(session, office_state(session), **options)


def ship(session: Session, team_id: int, agent_id: int, count: int, *, urgent: bool = False):
    board = Board(session)
    for number in range(count):
        task = board.create_task(team_id=team_id, title=f"T{number}", created_by="o", urgent=urgent)
        task.assignee_id, task.status = agent_id, TaskStatus.DONE
        session.add(task)
    session.flush()


def room(state: dict, room_id) -> dict:
    return next(r for r in state["rooms"] if r["id"] == room_id)


def test_the_clock_is_local_time(engine):
    with Session(engine) as session:
        clock = life(session, now=NOON_IN_JULY)["clock"]
        assert clock == {"hour": 12.5, "month": 7, "day": 14}
        assert life(session, now=NOON_IN_JULY, timezone="Asia/Tokyo")["clock"]["hour"] == 20.5


@pytest.mark.parametrize(
    ("done", "level"), [(0, 1), (1, 1), (2, 2), (5, 3), (10, 4), (20, 5), (99, 5)]
)
def test_levels_come_from_work_signed_off(done, level):
    assert level_for(done) == level


def test_rooms_level_up_and_the_captains_office_counts_everything(engine, ids):
    with Session(engine) as session:
        ship(session, ids.alpha, ids.ada, 5)
        ship(session, ids.beta, ids.cy, 2)
        state = life(session, now=NOON_IN_JULY)
        assert (room(state, ids.alpha)["done"], room(state, ids.alpha)["level"]) == (5, 3)
        assert room(state, ids.beta)["level"] == 2
        assert (room(state, "captain")["done"], room(state, "captain")["level"]) == (7, 3)


def test_urgent_work_lights_the_room_that_owns_it_and_the_captains(engine, ids):
    with Session(engine) as session:
        calm = life(session)
        assert not any(r["urgent"] for r in calm["rooms"])
        Board(session).create_task(team_id=ids.alpha, title="Fix", created_by="o", urgent=True)
        alarmed = life(session)
        assert room(alarmed, ids.alpha)["urgent"] and room(alarmed, "captain")["urgent"]
        assert not room(alarmed, ids.beta)["urgent"]
        ship(session, ids.beta, ids.cy, 1, urgent=True)  # finished urgent work is not an alarm
        assert not room(life(session), ids.beta)["urgent"]
    with Session(engine) as session:
        session.add(Directive(text="ERROR", urgent=True))
        session.flush()
        waiting = life(session)
        assert room(waiting, "captain")["urgent"] and not room(waiting, ids.alpha)["urgent"]


def test_a_lead_working_on_a_brief_is_in_a_meeting_with_the_captain(engine, ids):
    with Session(engine) as session:
        brief = Brief(team_id=ids.alpha, text="Add the guided   tour", created_by="Cap (Captain)")
        session.add(brief)
        session.flush()
        session.add(Activity(agent_id=ids.lena, about=f"brief:{brief.id}"))
        session.add(Activity(agent_id=ids.ada, about="task:1"))
        session.flush()
        state = life(session)
        meeting = {a["name"]: a["meeting"] for r in state["rooms"] for a in r["agents"]}
        assert meeting == {
            "Cap": "Add the guided tour",
            "Lena": "Add the guided tour",
            "Engineer 1": None, "Engineer 2": None, "QA": None, "Engineer": None,
        }  # fmt: skip


def test_the_wall_of_fame_ranks_this_months_sign_offs(engine, ids):
    with Session(engine) as session:
        ship(session, ids.alpha, ids.ada, 3)
        ship(session, ids.alpha, ids.bo, 1)
        ship(session, ids.beta, ids.cy, 3)
        fame = life(session)["fame"]
        assert fame == [
            {"id": ids.ada, "name": "Ada", "done": 3},
            {"id": ids.cy, "name": "Cy", "done": 3},
            {"id": ids.bo, "name": "Bo", "done": 1},
        ]
        next_year = datetime(2028, 1, 3, tzinfo=UTC)
        assert life(session, now=next_year)["fame"] == []  # a new month starts empty


def weather_from(payload: dict | None, status: int = 200) -> tuple[Weather, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload or {})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    return Weather(http, 51.5, -0.13, url="https://weather.test/now"), seen


@pytest.mark.parametrize(
    ("code", "kind"),
    [(0, "clear"), (1, "clear"), (3, "cloudy"), (45, "fog"), (61, "rain"), (80, "rain"),
     (73, "snow"), (95, "storm"), (1234, "clear")],
)  # fmt: skip
def test_weather_codes_become_what_the_office_can_show(code, kind):
    current = {"weather_code": code, "cloud_cover": 80, "temperature_2m": 6.5}
    weather, seen = weather_from({"current": current})
    assert weather.now() == {"kind": kind, "cloud": 0.8, "temperature": 6.5, "live": True}
    assert dict(seen[0].url.params) == {
        "latitude": "51.5",
        "longitude": "-0.13",
        "current": "weather_code,cloud_cover,temperature_2m",
    }
    weather.now()
    assert len(seen) == 1  # asked once, then remembered for a while


@pytest.mark.parametrize("broken", [(None, 500), ({"nothing": 1}, 200), ({"current": {}}, 200)])
def test_weather_trouble_just_means_a_clear_sky(broken):
    weather, _ = weather_from(*broken)
    assert weather.now() == {"kind": "clear", "cloud": 0.15, "temperature": None, "live": False}
    assert Weather(None, 0, 0).now()["live"] is False


def test_the_office_page_gets_all_of_it(engine):
    weather, _ = weather_from({"current": {"weather_code": 71, "cloud_cover": 100}})
    client = TestClient(create_app(engine, weather=weather, timezone="Europe/London"))
    state = client.get("/office/state").json()
    assert state["weather"]["kind"] == "snow" and 0 <= state["clock"]["hour"] < 24
    assert state["fame"] == [] and {"level", "done", "urgent"} <= set(state["rooms"][0])
    assert "meeting" in state["rooms"][0]["agents"][0]
