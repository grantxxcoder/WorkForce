"""Changing things from the office: the password, copying teams, roles, quick actions."""

import tomllib

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from workforce import staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.models import Agent, AgentKind, Role, Team
from workforce.seed import seed

KEY = {PASSWORD_HEADER: "open sesame"}


@pytest.fixture
def saved(tmp_path):
    return tmp_path / "office.toml"


@pytest.fixture
def api(engine, saved) -> TestClient:
    return TestClient(
        create_app(engine, password="open sesame", overlay=saved, max_running_agents=5)
    )


def copy(api, ids, count=2, **more):
    body = {"template_id": ids.alpha, "count": count, "project_id": ids.project, **more}
    return api.post("/office/admin/teams/copy", json=body, headers=KEY)


def test_nothing_is_changed_without_the_password(api, ids):
    assert copy(api, ids).status_code == 201
    for headers in ({}, {PASSWORD_HEADER: "guess"}):
        body = {"template_id": ids.alpha, "count": 1, "project_id": ids.project}
        assert api.post("/office/admin/teams/copy", json=body, headers=headers).status_code == 401
        assert api.post("/directives", json={"text": "x"}, headers=headers).status_code == 401
    assert api.post("/office/admin/unlock", headers=KEY).json() == {"ok": True}
    assert api.get("/office/state").status_code == 200  # looking is always allowed
    assert api.post("/office/mode", json={"text": "classic"}).status_code != 401  # so is the look


def test_with_no_password_set_the_controls_stay_shut_and_say_how_to_open_them(engine, ids):
    api = TestClient(create_app(engine))
    refused = api.post("/office/admin/unlock")
    assert refused.status_code == 403 and "WORKFORCE_OFFICE_PASSWORD" in refused.json()["detail"]
    assert api.get("/office/admin/options").json()["password_set"] is False
    assert api.post("/directives", json={"text": "x"}).status_code == 201  # as before


def test_copying_a_team_makes_the_same_structure_with_new_people(api, engine, ids, saved):
    reply = copy(api, ids, count=2).json()

    assert reply["teams"] == ["Alpha 1", "Alpha 2"]
    assert "at most 5 work at the same time" in reply["note"]
    with Session(engine) as session:
        roles = {r.id: r.name for r in session.exec(select(Role))}

        def shape(team_name: str) -> list[tuple[str, AgentKind]]:
            team = session.exec(select(Team).where(Team.name == team_name)).one()
            people = session.exec(select(Agent).where(Agent.team_id == team.id))
            return sorted((roles[a.role_id], a.kind) for a in people)

        assert shape("Alpha 1") == shape("Alpha") == shape("Alpha 2")
        names = [a.name for a in session.exec(select(Agent))]
        assert len(names) == len(set(names))
        lead = session.exec(
            select(Agent).join(Team).where(Team.name == "Alpha 1", Agent.kind == AgentKind.LEAD)
        ).one()
        assert lead.personality  # the people he talks to get a voice of their own
    assert copy(api, ids, count=1).json()["teams"] == ["Alpha 3"]  # never reuses a name
    rooms = [room["name"] for room in api.get("/office/state").json()["rooms"]]
    assert {"Alpha 1", "Alpha 2", "Alpha 3"} <= set(rooms)
    assert len(tomllib.loads(saved.read_text())["teams"]) == 3


def test_copies_are_limited_and_need_a_real_team(api, ids):
    assert copy(api, ids, count=0).status_code == 409
    assert copy(api, ids, count=11).status_code == 409
    missing = {"template_id": 999, "count": 1, "project_id": ids.project}
    assert api.post("/office/admin/teams/copy", json=missing, headers=KEY).status_code == 404


def test_what_was_done_in_the_office_survives_a_reseed_and_a_new_database(
    api, engine, ids, saved, tmp_path
):
    copy(api, ids, count=1)
    with Session(engine) as session:
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        new_team = session.exec(select(Team).where(Team.name == "Alpha 1")).one()
    change = {"write_scope": ["src/*", "CONTRIBUTING.md"], "allowed_tools": ["Read", "Edit"]}
    assert (
        api.post(f"/office/admin/roles/{engineer.id}", json=change, headers=KEY).status_code == 200
    )
    api.post(f"/office/admin/teams/{new_team.id}/retire", headers=KEY)

    with Session(engine) as session:  # a re-seed puts the role back as the seed file has it...
        role = session.get_one(Role, engineer.id)
        role.write_scope = ["src/*"]
        session.add(role)
        for team in session.exec(select(Team).where(Team.name == "Alpha 1")):
            team.retired = False
            session.add(team)
        staffing.apply_overlay(session, staffing.Overlay(saved))  # ...then this is applied
        session.commit()
        assert session.get_one(Role, engineer.id).write_scope == ["src/*", "CONTRIBUTING.md"]
        assert session.get_one(Team, new_team.id).retired is True


def test_a_role_can_only_be_given_tools_that_are_governed_and_paths_inside_the_project(api, engine):
    with Session(engine) as session:
        role = session.exec(select(Role).where(Role.name == "Engineer")).one()
    url = f"/office/admin/roles/{role.id}"
    shell = {"write_scope": ["src/*"], "allowed_tools": ["Read", "Bash"]}
    assert "cannot be governed" in api.post(url, json=shell, headers=KEY).json()["detail"]
    outside = {"write_scope": ["../other/*"], "allowed_tools": ["Read"]}
    assert api.post(url, json=outside, headers=KEY).status_code == 409
    with Session(engine) as session:
        assert "Bash" not in session.get_one(Role, role.id).allowed_tools


def test_teams_can_be_paused_retired_and_brought_back(api, engine, ids):
    assert api.post(f"/office/admin/teams/{ids.beta}/pause", headers=KEY).json()["paused"] is True
    assert api.post(f"/office/admin/teams/{ids.beta}/resume", headers=KEY).json()["paused"] is False
    assert api.post(f"/office/admin/teams/{ids.beta}/retire", headers=KEY).status_code == 200
    rooms = [room["name"] for room in api.get("/office/state").json()["rooms"]]
    assert "Beta" not in rooms
    options = api.get("/office/admin/options").json()
    assert next(t for t in options["teams"] if t["name"] == "Beta")["retired"] is True
    assert api.post(f"/office/admin/teams/{ids.beta}/restore", headers=KEY).status_code == 200
    assert api.post(f"/office/admin/teams/{ids.beta}/explode", headers=KEY).status_code == 404


def test_the_machine_share_is_set_from_the_office(api):
    assert api.post("/office/admin/machine", json={"text": "80%"}, headers=KEY).json() == {
        "share": 80
    }
    assert api.get("/office/admin/options").json()["share"] == 80
    assert api.post("/office/admin/machine", json={"text": "5%"}, headers=KEY).status_code == 409


def test_approving_from_the_office_needs_github_and_a_task_waiting(api, engine):
    assert api.post("/office/admin/tasks/1/approve", headers=KEY).status_code == 409
    assert api.post("/office/admin/runs/999/cancel", headers=KEY).status_code in (404, 409)


def test_the_saved_file_is_plain_toml_the_seed_can_read(engine, ids, saved):
    overlay = staffing.Overlay(saved)
    overlay.add("teams", {"name": 'Odd "name"', "type": "code", "project": "Demo", "max_agents": 3})
    overlay.add("teams", {"name": 'Odd "name"', "type": "code", "project": "Demo", "max_agents": 4})
    data = tomllib.loads(saved.read_text())
    assert data["teams"] == [
        {"name": 'Odd "name"', "type": "code", "project": "Demo", "max_agents": 4}
    ]
    with Session(engine) as session:
        seed(session, {"teams": [dict(row) for row in data["teams"]]})
        assert session.exec(select(Team).where(Team.name == 'Odd "name"')).one().max_agents == 4
