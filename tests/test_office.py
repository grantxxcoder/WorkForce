"""The office view's data: rooms, who is in them, and what each agent is doing."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from workforce.api.app import create_app
from workforce.board.service import Board
from workforce.models import Activity, Team, Transcript
from workforce.models import TaskStatus as S
from workforce.office import THEMES, describe_job, office_state


@pytest.fixture
def api(engine) -> TestClient:
    return TestClient(create_app(engine))


def agent_in(state: dict, name: str) -> dict:
    return next(a for room in state["rooms"] for a in room["agents"] if a["name"] == name)


def give_task(session: Session, ids, agent: int, title: str, *statuses: S) -> int:
    board = Board(session)
    task = board.create_task(team_id=ids.alpha, title=title, created_by="owner")
    board.assign(task.id, agent, actor="owner")
    for status in statuses:
        board.transition(task.id, status, actor="x")
    return task.id


def test_rooms_are_the_captains_office_then_one_per_team(engine):
    with Session(engine) as session:
        state = office_state(session)
    assert [(room["id"], room["name"]) for room in state["rooms"]] == [
        ("captain", "Captain's Office"),
        (1, "Alpha"),
        (2, "Beta"),
    ]
    assert [a["label"] for a in state["rooms"][0]["agents"]] == ["Cap (Captain)"]
    assert [a["name"] for a in state["rooms"][1]["agents"]] == ["Ada", "Bo", "Lena", "Quinn"]
    assert state["rooms"][1]["theme"] == "midnight-neon" and state["rooms"][0]["theme"] is None
    assert state["themes"] == list(THEMES) and len(THEMES) == 4


def test_agent_states_follow_what_is_running_and_what_is_blocked(engine, ids):
    with Session(engine) as session:
        running = give_task(session, ids, ids.ada, "Build it", S.READY, S.IN_PROGRESS)
        give_task(session, ids, ids.bo, "Stuck", S.READY, S.IN_PROGRESS, S.BLOCKED)
        session.add(Activity(agent_id=ids.ada, about=f"task:{running}"))
        session.add(Activity(agent_id=ids.quinn, about="qa:9"))
        session.commit()
        state = office_state(session)

    ada, bo, quinn, lena = (agent_in(state, name) for name in ("Ada", "Bo", "Quinn", "Lena"))
    assert (ada["online"], ada["state"], ada["doing"]) == (True, "working", "Working on task #1")
    assert ada["task"] == {"id": 1, "title": "Build it", "status": "in_progress"}
    assert (bo["online"], bo["state"], bo["task"]["status"]) == (False, "blocked", "blocked")
    assert (quinn["state"], quinn["doing"], quinn["task"]) == ("working", "Reviewing task #9", None)
    assert (lena["online"], lena["state"], lena["doing"]) == (False, "idle", "")
    assert state["summary"]["working"] == 2 and state["summary"]["blocked"] == 1
    assert state["summary"]["waiting_on_owner"] == 1  # the blocked task


def test_recent_output_is_newest_first_and_readable(engine, ids):
    report = {
        "notes": [],
        "team_notes": [],
        "status": "done",
        "summary": "Added it.",
        "question": "",
    }
    plan = {"decision": "plan", "tasks": [{"title": "A"}, {"title": "B"}], "question": ""}
    with Session(engine) as session:
        for about, reply, ok, cost in [
            ("task:1", json.dumps(report), True, 0.25),
            ("brief:2", json.dumps(plan), True, 0.5),
            ("task:3", "Reply did not follow the schema", False, 0.01),
            ("task:4", "x" * 2000, True, 0.0),
        ]:
            session.add(
                Transcript(
                    agent_id=ids.ada,
                    agent_label="Ada",
                    about=about,
                    prompt="p",
                    reply=reply,
                    ok=ok,
                    cost_usd=cost,
                )
            )
        session.commit()
        state = office_state(session)

    log = agent_in(state, "Ada")["log"]
    assert [entry["about"] for entry in log] == [
        "Working on task #4",
        "Working on task #3",
        "Planning brief #2",
        "Working on task #1",
    ]
    assert len(log[0]["text"]) == 703 and log[0]["text"].endswith("...")
    assert (log[1]["ok"], log[1]["text"]) == (False, "Reply did not follow the schema")
    assert log[2]["text"] == "plan - A; B"
    assert log[3]["text"] == "done - Added it."
    assert state["summary"]["spent_today_usd"] == 0.76


def test_job_descriptions():
    assert describe_job("approval:4") == "Giving final approval to task #4"
    assert describe_job("chat:1") == "Talking to the owner"
    assert describe_job("mystery:1") == "mystery:1"


def test_the_office_page_and_its_files_are_served(api):
    page = api.get("/office")
    assert page.status_code == 200 and "Work Force Office" in page.text
    files = ("office.js", "office.css", "vendor/three.module.min.js", "vendor/OrbitControls.js")
    for path in files:
        assert api.get(f"/office/static/{path}").status_code == 200, path
    script = api.get("/office/static/office.js").text
    assert "[ONLINE]" in script and "[OFFLINE]" in script
    assert all(theme in script for theme in THEMES)
    assert "http://" not in script and "https://" not in script  # nothing is loaded from outside


def test_a_room_theme_can_be_changed_and_is_remembered(api, engine, ids):
    changed = api.post(f"/office/teams/{ids.alpha}/theme", json={"text": "retro-terminal"})
    assert changed.json()["theme"] == "retro-terminal"
    assert api.get("/office/state").json()["rooms"][1]["theme"] == "retro-terminal"
    with Session(engine) as session:
        assert session.get_one(Team, ids.beta).theme == "midnight-neon"

    assert api.post(f"/office/teams/{ids.alpha}/theme", json={"text": "beige"}).status_code == 409
    assert api.post("/office/teams/99/theme", json={"text": "nordic-wood"}).status_code == 404
