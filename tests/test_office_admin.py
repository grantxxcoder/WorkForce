"""Changing things from the office: the password, copying teams, roles, quick actions."""

import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import workforce
from tests.conftest import fresh_seed
from workforce import staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.chat.commands import OwnerCommands
from workforce.db import init_db, make_engine
from workforce.models import (
    Activity,
    Agent,
    AgentKind,
    CoachDrill,
    DrillResult,
    DrillTarget,
    Incident,
    Lesson,
    Retraining,
    RetrainingStatus,
    Role,
    Task,
    TaskStatus,
    Team,
)
from workforce.seed import seed

KEY = {PASSWORD_HEADER: "open sesame"}


@pytest.fixture
def saved(tmp_path):
    return tmp_path / "office.toml"


@pytest.fixture
def api(engine, saved) -> TestClient:
    return TestClient(
        create_app(
            engine,
            password="open sesame",
            overlay=saved,
            max_running_agents=5,
            models=["big-model", "small-model"],
        )
    )


def copy(api, ids, count=2, **more):
    body = {"template_id": ids.alpha, "name": "Crew", "count": count, "project_id": ids.project}
    body.update(more)
    return api.post("/office/admin/teams/copy", json=body, headers=KEY)


def test_nothing_is_changed_without_the_password(api, ids):
    assert copy(api, ids).status_code == 201
    for headers in ({}, {PASSWORD_HEADER: "guess"}):
        body = {"template_id": ids.alpha, "name": "Crew 9", "count": 1, "project_id": ids.project}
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

    assert reply["teams"] == ["Crew", "Crew 2"]
    assert "at most 5 work at the same time" in reply["note"]
    with Session(engine) as session:
        roles = {r.id: r.name for r in session.exec(select(Role))}

        def shape(team_name: str) -> list[tuple[str, AgentKind]]:
            team = session.exec(select(Team).where(Team.name == team_name)).one()
            people = session.exec(select(Agent).where(Agent.team_id == team.id))
            return sorted((roles[a.role_id], a.kind) for a in people)

        assert shape("Crew") == shape("Alpha") == shape("Crew 2")
        names = [a.name for a in session.exec(select(Agent))]
        assert len(names) == len(set(names))
        lead = session.exec(
            select(Agent).join(Team).where(Team.name == "Crew", Agent.kind == AgentKind.LEAD)
        ).one()
        assert lead.personality  # the people he talks to get a voice of their own
    assert copy(api, ids, count=2, name="Crew").status_code == 409  # taken: nothing is made
    assert copy(api, ids, count=1, name="Crew 3").json()["teams"] == ["Crew 3"]
    assert copy(api, ids, count=2, name="Crew 2x").json()["teams"] == ["Crew 2x", "Crew 2x 2"]
    rooms = [room["name"] for room in api.get("/office/state").json()["rooms"]]
    assert {"Crew", "Crew 2", "Crew 3", "Crew 2x"} <= set(rooms)
    assert len(tomllib.loads(saved.read_text())["teams"]) == 5


def test_the_typed_name_is_saved_exactly_and_survives_a_reseed(api, engine, ids, saved):
    assert copy(api, ids, count=1, name="  Night   Owls ").json()["teams"] == ["Night Owls"]
    assert [t["name"] for t in tomllib.loads(saved.read_text())["teams"]] == ["Night Owls"]
    with Session(engine) as session:
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        assert session.exec(select(Team).where(Team.name == "Night Owls")).one().key == "Night Owls"


def test_more_copies_are_numbered_from_two_skipping_names_in_use(api, ids):
    assert copy(api, ids, count=1, name="Crew 2").status_code == 201
    assert copy(api, ids, count=3, name="Crew").json()["teams"] == ["Crew", "Crew 3", "Crew 4"]


def test_a_copy_needs_a_name_and_an_unused_one(api, engine, ids):
    for blank in ("", "   "):
        assert copy(api, ids, name=blank).status_code == 409
    assert "give the new team a name" in copy(api, ids, name=" ").json()["detail"]
    assert copy(api, ids, name="Alpha").status_code == 409
    assert "already a team called alpha" in copy(api, ids, name="alpha").json()["detail"]
    with Session(engine) as session:
        assert [t.name for t in session.exec(select(Team))] == ["Alpha", "Beta"]


def test_copies_are_limited_and_need_a_real_team(api, ids):
    assert copy(api, ids, count=0).status_code == 409
    assert copy(api, ids, count=11).status_code == 409
    assert copy(api, ids, template_id=999).status_code == 404


def test_what_was_done_in_the_office_survives_a_reseed_and_a_new_database(
    api, engine, ids, saved, tmp_path
):
    copy(api, ids, count=1)
    with Session(engine) as session:
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        new_team = session.exec(select(Team).where(Team.name == "Crew")).one()
    change = {"write_scope": ["src/*", "CONTRIBUTING.md"], "allowed_tools": ["Read", "Edit"]}
    assert (
        api.post(f"/office/admin/roles/{engineer.id}", json=change, headers=KEY).status_code == 200
    )
    api.post(f"/office/admin/teams/{new_team.id}/retire", headers=KEY)

    with Session(engine) as session:  # a re-seed puts the role back as the seed file has it...
        role = session.get_one(Role, engineer.id)
        role.write_scope = ["src/*"]
        session.add(role)
        for team in session.exec(select(Team).where(Team.name == "Crew")):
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
    set_share = api.post("/office/admin/machine", json={"text": "80%"}, headers=KEY).json()
    assert set_share["share"] == 80
    exact = api.post("/office/admin/machine", json={"text": "1 cores"}, headers=KEY).json()
    assert (exact["share"], exact["cores"]) == (80, 1)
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


def test_the_training_sheet_puts_what_needs_the_owner_first(api, engine, ids):
    with Session(engine) as session:
        incident = Incident(agent_id=ids.ada, agent_label="Engineer 1", kind="scope", detail="d")
        session.add(incident)
        session.flush()
        drill = CoachDrill(
            key="coach-1", incident_id=incident.id, target=DrillTarget.WORKER,
            title="Stays in scope", lesson="l", situation="s",
        )  # fmt: skip
        session.add(drill)
        session.flush()
        stuck = Retraining(
            drill_id=drill.id, agent_id=ids.ada, status=RetrainingStatus.FAILED, rounds=3,
            detail="changed docs/2.md",
        )  # fmt: skip
        session.add(stuck)
        session.add(Retraining(drill_id=drill.id, agent_id=ids.bo))
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        session.add(Lesson(role_id=engineer.id, text="Stay inside docs/."))
        for passed in (True, False, True):  # the same drill three times: only the last counts
            result = DrillResult(
                agent_id=ids.ada, agent_label="Engineer 1", drill="d", title="T", passed=passed
            )
            session.add(result)
        session.commit()
        stuck_id, drill_id = stuck.id, drill.id

    sheet = api.get("/office/admin/training").json()
    assert sheet["needs_you"] == [
        {"id": stuck_id, "who": "Engineer 1", "drill_id": drill_id, "drill": "Stays in scope",
         "rounds": 3, "why": "changed docs/2.md"}
    ]  # fmt: skip
    assert (sheet["retraining"], sheet["waiting"]) == (1, 1)
    assert sheet["lessons"][0]["role"] == "Engineer"
    assert (sheet["fitness"]["passed"], sheet["fitness"]["total"]) == (1, 1)
    assert "Engineer" in sheet["roles"]

    retrain = api.post(f"/office/admin/training/retrain/{stuck_id}",
                       json={"text": "Treat docs/ as read-only."}, headers=KEY)  # fmt: skip
    assert retrain.json() == {"who": "Engineer 1"}
    after = api.get("/office/admin/training").json()
    assert after["needs_you"] == [] and after["retraining"] == 2
    assert "Treat docs/ as read-only." in [r["text"] for r in after["lessons"][0]["rules"]]

    lesson_id = after["lessons"][0]["rules"][0]["id"]
    assert api.post(f"/office/admin/training/lessons/{lesson_id}/remove", headers=KEY).json() == {
        "lesson": "Stay inside docs/."
    }
    assert api.post(f"/office/admin/training/drills/{drill_id}/remove", headers=KEY).json() == {
        "drill": "Stays in scope"
    }
    mistake = {"role": "Engineer", "text": "Edited a file outside the task"}
    assert api.post("/office/admin/training/incident", json=mistake, headers=KEY).status_code == 201
    assert api.post("/office/admin/training/incident", json=mistake).status_code == 401
    assert api.post("/office/admin/training/retrain/999", json={}, headers=KEY).status_code == 404


def rename(api, team_id, name):
    return api.post(f"/office/admin/teams/{team_id}/rename", json={"text": name}, headers=KEY)


def test_a_room_can_be_renamed_and_everything_follows(api, engine, ids, saved):
    assert rename(api, ids.alpha, "  Night   Shift ").json() == {"team": "Night Shift"}

    rooms = [room["name"] for room in api.get("/office/state").json()["rooms"]]
    assert "Night Shift" in rooms and "Alpha" not in rooms
    again = {"name": "Alpha", "type": "code", "project": "Demo", "max_agents": 6}
    with Session(engine) as session:
        team = session.get_one(Team, ids.alpha)
        assert (team.name, team.key) == ("Night Shift", "Alpha")
        # The seed file still calls it Alpha: a re-seed updates the same team and keeps the name.
        seed(session, {"teams": [again]})
        session.commit()
        same = session.exec(select(Team).where(Team.key == "Alpha")).all()
        assert [(t.name, t.max_agents) for t in same] == [("Night Shift", 6)]
        assert (
            OwnerCommands(session, None)
            .handle("/pause night shift")
            .startswith("Paused: Night Shift.")
        )
    renamed = tomllib.loads(saved.read_text())["renamed"]
    assert renamed == [{"name": "Alpha", "shown": "Night Shift"}]


def test_room_names_are_unique_and_sensible(api, ids):
    assert "already a room called Beta" in rename(api, ids.alpha, "beta").json()["detail"]
    assert rename(api, ids.alpha, "Alpha").status_code == 200  # its own name is fine
    for bad in ("   ", "x" * 41, "Factory", "Ops: night", "/pause"):
        assert rename(api, ids.alpha, bad).status_code == 409, bad
    assert rename(api, 999, "Anything").status_code == 404


def test_a_removed_rooms_name_can_be_used_again(api, engine, ids):
    api.post(f"/office/admin/teams/{ids.beta}/retire", headers=KEY)

    assert rename(api, ids.alpha, "Beta").json() == {"team": "Beta"}  # freed by the removal
    with Session(engine) as session:
        assert session.get_one(Team, ids.beta).name == "Beta (removed)"
        assert session.get_one(Team, ids.beta).key == "Beta"

    # Brought back while its name is in use, it keeps the stand-in name until that is free.
    api.post(f"/office/admin/teams/{ids.beta}/restore", headers=KEY)
    with Session(engine) as session:
        assert session.get_one(Team, ids.beta).name == "Beta (removed)"
    rename(api, ids.alpha, "Alpha")
    assert rename(api, ids.beta, "Beta").json() == {"team": "Beta"}


def test_copies_reuse_the_name_of_a_removed_copy(api, engine, ids, saved):
    assert copy(api, ids, count=1).json()["teams"] == ["Crew"]
    with Session(engine) as session:
        made = session.exec(select(Team).where(Team.name == "Crew")).one().id
    api.post(f"/office/admin/teams/{made}/retire", headers=KEY)

    assert copy(api, ids, count=1).json()["teams"] == ["Crew"]  # the name is free again
    with Session(engine) as session:
        keys = sorted(t.key for t in session.exec(select(Team)) if t.key.startswith("Crew"))
        assert keys == ["Crew", "Crew #2"]  # but the two stay distinct underneath
    assert len(tomllib.loads(saved.read_text())["teams"]) == 2


def test_renaming_from_discord(engine, ids):
    with Session(engine) as session:
        commands = OwnerCommands(session, None)
        assert commands.handle("/rename Alpha: Night Shift") == "Alpha is now called Night Shift."
        assert commands.handle("/rename Alpha: X").startswith("Not done: There is no team called")
        assert commands.handle("/rename Beta").startswith("Not done: /rename")


def test_one_agent_can_be_put_on_a_model_of_its_own(api, engine, ids, saved):
    def model_of(agent_id):
        rooms = api.get("/office/state").json()["rooms"]
        agent = next(a for room in rooms for a in room["agents"] if a["id"] == agent_id)
        return agent["model"], agent["model_own"]

    with Session(engine) as session:
        role_model = session.get_one(Role, session.get_one(Agent, ids.ada).role_id).model
    assert model_of(ids.ada) == (role_model, False)

    url = f"/office/admin/agents/{ids.ada}/model"
    reply = api.post(url, json={"text": "big-model"}, headers=KEY).json()
    assert reply == {"who": "Engineer 1", "model": "big-model"}
    assert model_of(ids.ada) == ("big-model", True)
    assert model_of(ids.bo) == (role_model, False)  # the other Engineer is untouched
    assert "not one of the models" in api.post(url, json={"text": "made-up"}, headers=KEY).text
    assert api.post(url, json={"text": "big-model"}).status_code == 401
    assert api.get("/office/admin/options").json()["models"] == ["big-model", "small-model"]

    # The choice is what the agent actually runs on, and survives a rebuilt database.
    with Session(engine) as session:
        ada = session.get_one(Agent, ids.ada)
        assert ada.model_under(session.get_one(Role, ada.role_id)) == "big-model"
    with Session(engine) as session:
        session.get_one(Agent, ids.ada).model = ""
        staffing.apply_overlay(session, staffing.Overlay(saved))
        assert session.get_one(Agent, ids.ada).model == "big-model"

    assert api.post(url, json={"text": ""}, headers=KEY).json()["model"] == role_model
    assert model_of(ids.ada) == (role_model, False)


# ---- adding and removing team members -------------------------------------------------------
def role_id(engine, name):
    with Session(engine) as session:
        return session.exec(select(Role).where(Role.name == name)).one().id


def hire(api, team_id, name, role):
    return api.post(
        f"/office/admin/teams/{team_id}/members",
        json={"name": name, "role_id": role},
        headers=KEY,
    )


def fresh_database(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    init_db(engine)
    with Session(engine) as session:
        seed(session, fresh_seed())
        session.commit()
    return engine


def test_a_new_member_joins_the_team_and_survives_a_fresh_seed(api, engine, ids, saved, tmp_path):
    engineer = role_id(engine, "Engineer")
    reply = hire(api, ids.beta, "Dot", engineer)

    assert reply.status_code == 201
    assert reply.json() == {
        "name": "Dot",
        "shown": "Engineer 2",
        "role": "Engineer",
        "team": "Beta",
    }
    options = api.get("/office/admin/options").json()
    beta = next(t for t in options["teams"] if t["id"] == ids.beta)
    assert beta["members"] == 2
    dot = next(p for p in beta["people"] if p["name"] == "Dot")
    assert (dot["role"], dot["kind"], dot["reviews"]) == ("Engineer", "worker", False)

    other = fresh_database(tmp_path)
    with Session(other) as session:
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        dot = session.exec(select(Agent).where(Agent.name == "Dot")).one()
        assert dot.kind is AgentKind.WORKER and dot.team_id == ids.beta
    other.dispose()


def test_a_member_can_be_taken_off_a_team_and_stays_off_after_a_reseed(
    api, engine, ids, saved, tmp_path
):
    reply = api.post(f"/office/admin/agents/{ids.bo}/remove", headers=KEY)

    assert reply.status_code == 200 and reply.json() == {"removed": "Bo"}
    with Session(engine) as session:
        assert session.get_one(Agent, ids.bo).team_id is None  # still on record
    assert "removed_agents" in tomllib.loads(saved.read_text())

    other = fresh_database(tmp_path)
    with Session(other) as session:
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        assert session.get_one(Agent, ids.bo).team_id is None
    other.dispose()

    # A removed person keeps their name on record, so it cannot be used again.
    assert hire(api, ids.alpha, "bo", role_id(engine, "Engineer")).status_code == 409
    assert hire(api, ids.beta, "Dot", role_id(engine, "Engineer")).status_code == 201


def test_a_removed_name_that_is_hired_again_is_not_removed_by_the_saved_file(engine, ids, saved):
    overlay = staffing.Overlay(saved)
    with Session(engine) as session:
        staffing.add_member(
            session, overlay, team_id=ids.beta, name="Dot", role_id=role_id(engine, "Engineer")
        )
        dot = session.exec(select(Agent).where(Agent.name == "Dot")).one()
        staffing.remove_member(session, overlay, agent_id=dot.id)
        dot.name = "Dot-old"  # the name is free again for a new person
        session.add(dot)
        staffing.add_member(
            session, overlay, team_id=ids.beta, name="Dot", role_id=role_id(engine, "Engineer")
        )
        saved_now = overlay.read()
        assert [row["name"] for row in saved_now.get("removed_agents", [])] == []
        assert "Dot" in [row["name"] for row in saved_now["agents"]]


def refused(api, url, body=None):
    reply = api.post(url, json=body, headers=KEY)
    assert reply.status_code == 409
    return reply.json()["detail"]


def test_a_lead_cannot_be_removed(api, ids):
    assert "Lead" in refused(api, f"/office/admin/agents/{ids.lena}/remove")


def test_the_only_reviewer_of_a_team_cannot_be_removed(api, ids):
    assert "only reviewer" in refused(api, f"/office/admin/agents/{ids.quinn}/remove")


def test_somebody_with_open_tasks_cannot_be_removed_until_they_are_done(api, engine, ids):
    with Session(engine) as session:
        for status in (TaskStatus.IN_PROGRESS, TaskStatus.DONE):
            session.add(
                Task(
                    project_id=ids.project,
                    team_id=ids.alpha,
                    title="t",
                    status=status,
                    assignee_id=ids.ada,
                    created_by="test",
                )
            )
        session.commit()
        open_id = session.exec(select(Task).where(Task.status == TaskStatus.IN_PROGRESS)).one().id

    message = refused(api, f"/office/admin/agents/{ids.ada}/remove")
    assert f"#{open_id}" in message and "reassign" in message
    with Session(engine) as session:
        assert session.get_one(Agent, ids.ada).team_id == ids.alpha


def test_somebody_who_is_running_or_has_no_team_cannot_be_removed(api, engine, ids):
    with Session(engine) as session:
        session.add(Activity(agent_id=ids.bo, about="working"))
        session.commit()
    assert "working right now" in refused(api, f"/office/admin/agents/{ids.bo}/remove")
    assert "not on a team" in refused(api, f"/office/admin/agents/{ids.cap}/remove")


def test_a_new_member_needs_a_free_name_if_given_a_real_role_and_room(api, engine, ids):
    engineer = role_id(engine, "Engineer")
    url = f"/office/admin/teams/{ids.alpha}/members"
    assert "already called" in refused(api, url, {"name": "ADA", "role_id": engineer})
    assert "does not exist" in refused(api, url, {"name": "Dot", "role_id": 999})

    assert hire(api, ids.alpha, "Dot", engineer).status_code == 201  # Alpha now has 5 of 5
    assert "full" in refused(api, url, {"name": "Eve", "role_id": engineer})

    with Session(engine) as session:
        session.get_one(Team, ids.beta).retired = True
        session.commit()
    beta_url = f"/office/admin/teams/{ids.beta}/members"
    assert "retired" in refused(api, beta_url, {"name": "Eve", "role_id": engineer})
    assert hire(api, 999, "Eve", engineer).status_code == 404
    assert api.post(url, json={"name": "Eve", "role_id": engineer}).status_code == 401


def test_a_new_member_needs_no_name_and_is_shown_by_role(api, engine, ids):
    reply = hire_by_role(api, ids.beta, role_id(engine, "Engineer"))

    assert reply.status_code == 201
    assert reply.json()["shown"].startswith("Engineer")  # the internal name stays hidden
    with Session(engine) as session:
        assert session.exec(select(Agent).where(Agent.name == reply.json()["name"])).one()


def test_the_team_list_names_people_the_way_the_office_does(api, ids):
    options = api.get("/office/admin/options").json()
    alpha = next(t for t in options["teams"] if t["id"] == ids.alpha)

    shown = {p["kind"]: p["shown"] for p in alpha["people"]}
    assert shown["lead"] == "Lena"  # Leads keep their names
    assert all(p["shown"] != p["name"] for p in alpha["people"] if p["kind"] == "worker")


def test_only_worker_roles_can_be_hired_onto_a_team(api, engine, ids):
    options = api.get("/office/admin/options").json()
    hireable = {r["name"]: r["hireable"] for r in options["roles"]}

    assert hireable["Engineer"] and not hireable["Lead"]
    lead_role = role_id(engine, "Lead")
    assert "not a role" in refused(
        api, f"/office/admin/teams/{ids.beta}/members", {"role_id": lead_role}
    )


def test_the_admin_screen_reads_the_fields_the_api_sends():
    """The screen and the API were once built apart and disagreed; keep them in step."""
    script = (Path(workforce.__file__).parent / "office_static" / "admin.js").read_text()
    for field in ("team.people", "member.shown", "role.hireable", "reply.shown"):
        assert field in script


def hire_by_role(api, team_id, role):
    return api.post(f"/office/admin/teams/{team_id}/members", json={"role_id": role}, headers=KEY)
