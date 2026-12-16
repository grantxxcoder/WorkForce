"""The office view's data: rooms, who is in them, and what each agent is doing."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from workforce.api.app import create_app
from workforce.board.service import Board
from workforce.models import Activity, DrillResult, Team, TeamType, Transcript
from workforce.models import TaskStatus as S
from workforce.office import THEMES, describe_job, office_state


@pytest.fixture
def api(engine) -> TestClient:
    return TestClient(create_app(engine))


def agent_in(state: dict, name: str) -> dict:
    return next(a for room in state["rooms"] for a in room["agents"] if a["name"] == name)


def test_members_show_their_teams_project_and_others_have_none(engine):
    with Session(engine) as session:
        session.add(Team(name="Empty", type=TeamType.CODE, project_id=1))
        session.commit()
        state = office_state(session)
    assert agent_in(state, "Engineer 1")["project"] == "Demo"
    assert agent_in(state, "Engineer 1")["project"] == agent_in(state, "Lena")["project"]
    assert agent_in(state, "Cap")["project"] is None
    empty = next(room for room in state["rooms"] if room["name"] == "Empty")
    assert empty["agents"] == []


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
    assert [a["name"] for a in state["rooms"][1]["agents"]] == [
        "Engineer 1",
        "Engineer 2",
        "Lena",
        "QA",
    ]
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

    ada, bo, quinn, lena = (
        agent_in(state, name) for name in ("Engineer 1", "Engineer 2", "QA", "Lena")
    )
    assert (ada["online"], ada["state"], ada["doing"]) == (True, "working", "Working on task #1")
    assert ada["task"] == {"id": 1, "title": "Build it", "status": "in_progress"}
    assert (bo["online"], bo["state"], bo["task"]["status"]) == (False, "blocked", "blocked")
    assert (quinn["state"], quinn["doing"], quinn["task"]) == ("working", "Reviewing task #9", None)
    assert (lena["online"], lena["state"], lena["doing"]) == (False, "idle", "")
    assert state["summary"]["working"] == 2 and state["summary"]["blocked"] == 1
    assert state["summary"]["waiting_on_owner"] == 1  # the blocked task
    assert (ada["open_tasks"], bo["open_tasks"], lena["open_tasks"]) == (1, 1, 0)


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

    log = agent_in(state, "Engineer 1")["log"]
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
    assert state["summary"]["spent_month_usd"] == 0.76
    assert state["summary"]["monthly_cap_usd"] == 100.0


def test_job_descriptions():
    assert describe_job("approval:4") == "Giving final approval to task #4"
    assert describe_job("chat:1") == "Talking to the owner"
    assert describe_job("mystery:1") == "mystery:1"


def test_the_office_page_and_its_files_are_served(api):
    page = api.get("/office")
    assert page.status_code == 200 and "Work Force Office" in page.text
    files = (
        "office.js",
        "kit.js",
        "props.js",
        "office.css",
        "vendor/three.module.min.js",
        "vendor/OrbitControls.js",
    )
    for path in files:
        assert api.get(f"/office/static/{path}").status_code == 200, path
    fetched = api.get("/office/static/office.js")
    assert fetched.headers["cache-control"] == "no-cache", "an update must show on refresh"
    script = fetched.text
    assert "[ONLINE]" in script and "[OFFLINE]" in script
    assert "class WallBoard" in script and "boardRoomId" in script
    assert all(theme in script for theme in THEMES)
    assert "No project" in script and "No one is in this room yet." in script
    furniture = api.get("/office/static/props.js").text
    for prop in (
        "sofa",
        "coffeeCounter",
        "arcade",
        "pingPong",
        "spendMeter",
        "whiteboard",
        "beacon",
    ):
        assert f"export function {prop}(" in furniture, prop
    for text in (script, furniture):
        assert "http://" not in text and "https://" not in text  # nothing loaded from outside


def test_one_menu_holds_the_views_and_the_actions(api):
    page = api.get("/office").text
    assert 'id="menu-btn"' in page and 'id="side"' in page
    assert 'data-tab="views"' in page and 'data-tab="actions"' in page
    assert 'data-view="agents"' in page and 'data-admin="waiting"' in page
    for name in ("menu.js", "agents.js"):
        assert f'<script type="module" src="/office/static/{name}"></script>' in page
        assert api.get(f"/office/static/{name}").status_code == 200
    assert 'data-admin="home">Actions' not in api.get("/office/static/office.js").text  # no bar


def test_the_agents_view_gets_a_tile_for_everyone(api, engine, ids):
    with Session(engine) as session:
        give_task(session, ids, ids.ada, "Fix login", S.READY)
        session.add(Transcript(agent_id=ids.ada, agent_label="x", about="task:1", prompt="p",
                               reply="r", ok=True, cost_usd=0.25))  # fmt: skip
        for drill, passed in (("scope", False), ("scope", True), ("schema", False)):
            session.add(DrillResult(agent_id=ids.ada, agent_label="x", drill=drill, title=drill,
                                    passed=passed))  # fmt: skip
        session.commit()
        everyone = {a["name"] for room in office_state(session)["rooms"] for a in room["agents"]}

    tiles = {tile["name"]: tile for tile in api.get("/office/agents").json()["agents"]}

    assert set(tiles) == everyone
    ada = next(tile for tile in tiles.values() if tile["id"] == ids.ada)
    assert ada["team"] == "Alpha" and ada["project"] == "Demo" and ada["role"]
    assert ada["task"]["title"] == "Fix login" and ada["state"] == "idle"
    assert ada["spend_week_usd"] == 0.25 and ada["last_active"]
    assert ada["fitness"] == {"passed": 1, "total": 2}, "the latest result on each drill"
    assert isinstance(ada["tools"], list) and isinstance(ada["write_scope"], list)
    cap = tiles["Cap"]
    assert cap["team"] == "Captain's Office" and cap["project"] is None
    assert cap["fitness"] is None and cap["last_active"] is None and cap["spend_week_usd"] == 0


def test_the_help_sheet_gets_every_chat_command_and_terminal_command(api):
    help_ = api.get("/office/help").json()
    assert all(command in help_["chat"] for command in ("/train - ", "/morning", "/binder"))
    assert "Nothing spends tokens by itself" in help_["chat"]
    named = {entry["name"]: entry["does"] for entry in help_["terminal"]}
    assert {"doctor", "fitness", "seed"} <= set(named) and all(named.values())
    assert "/office/help" in api.get("/office/static/admin.js").text


def test_nobody_shares_a_place_to_relax_and_a_tile_has_a_portrait_by_role(api):
    office = api.get("/office/static/office.js").text
    assert "% spots.length" not in office and "% socialSpots.length" not in office
    tiles = api.get("/office/static/agents.js").text
    assert "lookOf(agent.role)" in tiles and "${portrait(agent)}" in tiles
    # One source for how a role looks, used by the 3D figure and the tile alike.
    assert api.get("/office/static/looks.js").status_code == 200
    assert "lookOf(agent.role)" in office and 'from "./looks.js"' in tiles


def test_the_atrium_has_many_places_to_be_shared_out_one_at_a_time(api):
    campus = api.get("/office/static/campus.js").text
    places = ("chessTable", "standingTable", "props.pingPong", "props.arcade", "props.beanBags")
    for place in (*places, "props.vendingMachine"):
        assert f"{place}(theme)" in campus, place
    assert campus.count("bench(") >= 6, "the two old benches, three new ones, and the function"
    assert "places.some((spots) => spots.length > turn)" in campus, "one from each place first"
    # Furnished a bay at a time for as far as the rooms run, not only at the near end.
    assert "FIRST_STRETCH + bay * BAY + 10 <= end" in campus


def test_factory_gauge_bars_are_sized_by_the_whole_machine(api):
    script = api.get("/office/static/factory.js").text
    cores = next(line for line in script.splitlines() if line.strip().startswith('bar("CORES"'))
    memory = next(line for line in script.splitlines() if line.strip().startswith('bar("MEMORY"'))
    assert "state.used.cores, box_.cores," in cores
    assert "state.used.memory_gb, box_.memory_gb," in memory
    assert "state.used.cores, box_.allowed_cores" not in cores
    assert "state.used.memory_gb, box_.allowed_memory_gb" not in memory


def test_a_room_theme_can_be_changed_and_is_remembered(api, engine, ids):
    changed = api.post(f"/office/teams/{ids.alpha}/theme", json={"text": "retro-terminal"})
    assert changed.json()["theme"] == "retro-terminal"
    assert api.get("/office/state").json()["rooms"][1]["theme"] == "retro-terminal"
    with Session(engine) as session:
        assert session.get_one(Team, ids.beta).theme == "midnight-neon"

    assert api.post(f"/office/teams/{ids.alpha}/theme", json={"text": "beige"}).status_code == 409
    assert api.post("/office/teams/99/theme", json={"text": "nordic-wood"}).status_code == 404


def cards(state: dict, room: int) -> dict[str, list[int]]:
    return {c["key"]: [card["id"] for card in c["cards"]] for c in state["rooms"][room]["board"]}


def test_wall_boards_fold_states_into_five_columns(engine, ids):
    with Session(engine) as session:
        give_task(session, ids, ids.ada, "Backlog")
        give_task(session, ids, ids.ada, "Ready", S.READY)
        give_task(session, ids, ids.bo, "Doing", S.READY, S.IN_PROGRESS)
        give_task(session, ids, ids.ada, "QA", S.READY, S.IN_PROGRESS, S.IN_QA)
        give_task(session, ids, ids.ada, "Lead", S.READY, S.IN_PROGRESS, S.IN_QA, S.IN_LEAD_REVIEW)
        give_task(session, ids, ids.ada, "Stuck in QA", S.READY, S.IN_PROGRESS, S.IN_QA, S.BLOCKED)
        cancelled = give_task(session, ids, ids.ada, "Dropped", S.READY)
        Board(session).transition(cancelled, S.CANCELLED, actor="owner")
        other = Board(session).create_task(team_id=ids.beta, title="Beta work", created_by="o")
        session.commit()
        state = office_state(session)

    alpha = state["rooms"][1]["board"]
    assert [(c["key"], c["label"]) for c in alpha] == [
        ("todo", "To do"),
        ("doing", "Doing"),
        ("review", "Review"),
        ("signoff", "Sign-off"),
        ("done", "Done"),
    ]
    assert cards(state, 1) == {
        "todo": [1, 2],
        "doing": [3],
        "review": [4, 5, 6],
        "signoff": [],
        "done": [],
    }
    stuck = alpha[2]["cards"][2]
    assert (stuck["blocked"], stuck["status"], stuck["assignee_id"]) == (True, "blocked", ids.ada)
    assert cards(state, 2)["todo"] == [other.id]
    # The Captain's wall shows every team's work together.
    assert cards(state, 0)["todo"] == [1, 2, other.id] and cards(state, 0)["review"] == [4, 5, 6]


def test_done_keeps_only_the_most_recent_five(engine, ids):
    path = (S.READY, S.IN_PROGRESS, S.IN_QA, S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF, S.DONE)
    with Session(engine) as session:
        finished = [give_task(session, ids, ids.ada, f"T{n}", *path) for n in range(7)]
        session.commit()
        done = office_state(session)["rooms"][1]["board"][4]
    assert [card["id"] for card in done["cards"]] == finished[:1:-1]  # newest first
    assert done["hidden"] == 2


def test_the_latest_request_and_the_cap_are_reported(engine, api):
    from workforce.owner import OwnerDesk

    with Session(engine) as session:
        assert office_state(session)["latest_request"] is None
        OwnerDesk(session).direct("Add a greeting")
        OwnerDesk(session).direct("Add a Warrior theme")
        session.commit()
        state = office_state(session, monthly_cap_usd=40)
    assert state["latest_request"] == {"id": 2, "text": "Add a Warrior theme", "status": "open"}
    assert state["summary"]["monthly_cap_usd"] == 40
    assert api.get("/office/state").json()["summary"]["monthly_cap_usd"] == 100.0


def test_the_training_room_appears_with_a_coach_and_shows_who_is_training(engine, ids):
    from tests.test_training import coach_seed
    from workforce.models import CoachDrill, DrillTarget, IncidentStatus, RetrainingStatus
    from workforce.seed import seed
    from workforce.training import incidents
    from workforce.training.workflow import enrol

    with Session(engine) as session:
        assert [room["id"] for room in office_state(session)["rooms"]] == ["captain", 1, 2]
        seed(session, coach_seed())
        waiting = incidents.report(session, ids.bo, incidents.SCOPE, "Edited the CI file")
        drilled = incidents.report(session, ids.ada, incidents.REVIEW, "Sent back three times")
        drilled.status = IncidentStatus.DRILLED
        drill = CoachDrill(
            key="coach-2-x", incident_id=drilled.id, target=DrillTarget.WORKER,
            title="Reads the task twice", lesson="l", situation="s",
        )  # fmt: skip
        session.add(drill)
        session.flush()
        due = enrol(session, drill.id, ids.ada, ordered_by="Coach")
        failed = enrol(session, drill.id, ids.cy, ordered_by="Coach")
        failed.status = RetrainingStatus.FAILED
        session.add(Activity(agent_id=ids.ada, about=f"retrain:{due.id}"))
        session.commit()
        state = office_state(session)

    captain, training, *_ = state["rooms"]
    assert (captain["id"], training["id"], training["name"]) == (
        "captain",
        "training",
        "Training Room",
    )
    assert [agent["label"] for agent in training["agents"]] == ["Coach"]
    cards = {c["key"]: [(x["id"], x["blocked"]) for x in c["cards"]] for c in training["board"]}
    assert cards == {
        "incident": [(f"I{waiting.id}", False)],
        "due": [(f"R{due.id}", False)],
        "coaching": [],
        "passed": [],
        "failed": [(f"R{failed.id}", True)],
    }
    ada, bo = agent_in(state, "Engineer 1"), agent_in(state, "Engineer 2")
    assert (ada["training"], ada["doing"], bo["training"]) == (
        True,
        "Taking a training drill",
        False,
    )


def test_the_whole_office_can_switch_to_the_smart_operator_look(engine):
    from fastapi.testclient import TestClient

    from workforce.api.app import create_app

    client = TestClient(create_app(engine))
    state = client.get("/office/state").json()
    assert state["mode"] == "default"
    assert state["modes"] == [
        {"key": "default", "label": "Default"},
        {"key": "smart-operator", "label": "Smart Operator AI"},
    ]
    assert client.post("/office/mode", json={"text": "smart-operator"}).json() == {
        "mode": "smart-operator"
    }
    assert client.get("/office/state").json()["mode"] == "smart-operator"
    refused = client.post("/office/mode", json={"text": "disco"})
    assert refused.status_code == 409 and "Choose one of: default, smart-operator" in refused.text
    assert client.get("/office/state").json()["mode"] == "smart-operator"


ARCHIVIST_SEED = {
    "roles": [
        {
            "name": "Archivist",
            "purpose": "Keep the binder true to the code.",
            "allowed_tools": ["Read", "Edit", "Write"],
            "write_scope": ["manual/*"],
            "instructions": "Write like a manual.",
            "model": "claude-sonnet-5-5",
        }
    ],
    "agents": [{"name": "Dewey", "kind": "archivist", "role": "Archivist"}],
}


def test_the_burrow_appears_last_with_the_archivist_shown_by_role(engine):
    from workforce.seed import seed

    with Session(engine) as session:
        before = [room["id"] for room in office_state(session)["rooms"]]
        seed(session, json.loads(json.dumps(ARCHIVIST_SEED)))
        session.commit()
        rooms = office_state(session)["rooms"]

    assert [room["id"] for room in rooms] == [*before, "burrow"]  # no room moves
    burrow = rooms[-1]
    assert burrow["name"] == "The Burrow"
    assert [agent["label"] for agent in burrow["agents"]] == ["Archivist"]
    assert [column["key"] for column in burrow["board"]] == ["revisit", "writing", "current"]


def test_the_archivist_belongs_to_no_team_and_there_is_only_one(engine):
    import pytest

    from workforce.seed import SeedError, seed

    on_a_team = json.loads(json.dumps(ARCHIVIST_SEED))
    on_a_team["agents"][0]["team"] = "Alpha"
    second = json.loads(json.dumps(ARCHIVIST_SEED))
    second["agents"][0]["name"] = "Melvil"
    with Session(engine) as session:
        with pytest.raises(SeedError, match="no team"):
            seed(session, on_a_team)
        session.rollback()
        seed(session, json.loads(json.dumps(ARCHIVIST_SEED)))
        with pytest.raises(SeedError, match="only one Archivist"):
            seed(session, second)


def test_the_example_seed_has_an_archivist_who_may_only_write_the_binder():
    import tomllib
    from pathlib import Path

    data = tomllib.loads((Path(__file__).parents[1] / "config" / "seed.example.toml").read_text())
    role = next(r for r in data["roles"] if r["name"] == "Archivist")
    assert role["write_scope"] == ["manual/*"]
    assert any(a.get("kind") == "archivist" for a in data["agents"])


def test_the_campus_is_served_and_the_office_draws_it(api):
    site = api.get("/office/static/site.js")
    assert site.status_code == 200
    for part in ("export function build", "slotOf", "STOREY", "highlight(owner)"):
        assert part in site.text
    office = api.get("/office/static/office.js").text
    for part in ("siteParts.build", "towerPanel", 'data-room="campus"', "world.land"):
        assert part in office
    assert "land, trees" in api.get("/office/static/world.js").text
