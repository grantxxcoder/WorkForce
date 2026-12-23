"""People: the host, anyone he adds, and which teams and agents are whose."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import _role, fresh_seed
from workforce import engagement, people, staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import Board, BoardError
from workforce.chain import ChainOfCommand
from workforce.models import Agent, Brief, Directive, Person, PlanStatus, TaskStatus, Team
from workforce.office import agents_directory, office_state
from workforce.seed import SeedError, seed

KEY = {PASSWORD_HEADER: "open sesame"}
HERS = {PASSWORD_HEADER: "correct horse"}


@pytest.fixture
def api(engine) -> TestClient:
    return TestClient(create_app(engine, password="open sesame", owner_name="Grant"))


def with_a_second_person(engine) -> None:
    """Sam has a team of her own, Gamma, and a Captain of her own, Sky."""
    data = fresh_seed()
    data["people"] = [{"name": "Sam", "rank": 5}]
    data["teams"].append({"name": "Gamma", "type": "code", "project": "Demo", "person": "Sam"})
    data["agents"] += [
        {"name": "Sky", "kind": "captain", "role": "Captain", "person": "Sam"},
        {"name": "Gil", "kind": "lead", "role": "Lead", "team": "Gamma"},
        {"name": "Gus", "role": "Engineer", "team": "Gamma"},
    ]
    with Session(engine) as session:
        seed(session, json.loads(json.dumps(data)))
        session.commit()


def test_everything_that_was_there_is_the_hosts(engine, ids):
    with Session(engine) as session:
        host = people.host(session)
        assert (host.name, host.host, host.rank) == ("Grant", True, 100)
        assert people.host(session).id == host.id, "made once"
        [row] = people.listing(session)
        assert row["teams"] == 2 and row["agents"] == 6 and row["can_sign_in"]
        assert {room["owner"] for room in office_state(session)["rooms"]} == {"Grant"}
        assert people.owner_of(session, session.get_one(Agent, ids.ada)).host


def test_a_second_person_has_teams_and_a_captain_of_their_own(engine, ids):
    with_a_second_person(engine)
    with Session(engine) as session:
        sam = people.named(session, "Sam")
        gus = session.exec(select(Agent).where(Agent.name == "Gus")).one()
        gil = session.exec(select(Agent).where(Agent.name == "Gil")).one()
        sky = session.exec(select(Agent).where(Agent.name == "Sky")).one()
        chain = ChainOfCommand(session)

        assert people.owner_of(session, gus).name == "Sam"
        assert people.owner_of(session, sky).name == "Sam"
        assert chain.superior_of(gus).id == gil.id
        assert chain.superior_of(gil).id == sky.id, "her Lead answers to her Captain"
        assert chain.captain().id == ids.cap, "with nobody named, the host's Captain"
        assert chain.captain(sam.id).id == sky.id
        assert chain.superior_of(session.get_one(Agent, ids.lena)).id == ids.cap

        rooms = {room["name"]: room for room in office_state(session)["rooms"]}
        assert rooms["Gamma"]["owner"] == "Sam" and rooms["Alpha"]["owner"] == "Grant"
        assert [a["name"] for a in rooms["Sam's Captain"]["agents"]] == ["Sky"]
        assert [a["name"] for a in rooms["Captain's Office"]["agents"]] == ["Cap"]
        tiles = {tile["name"]: tile["owner"] for tile in agents_directory(session)}
        assert tiles["Sky"] == "Sam" and tiles["Gil"] == "Sam" and tiles["Cap"] == "Grant"
        sams = next(row for row in people.listing(session) if row["name"] == "Sam")
        assert (sams["teams"], sams["agents"], sams["can_sign_in"]) == (1, 3, False)

        graph = engagement.graph(session)
        top = [node["label"] for node in graph["nodes"] if node["level"] == 0]
        assert top == ["You", "Sam"]
        line = next(edge for edge in graph["edges"] if edge["from"] == f"agent:{sky.id}")
        assert line["to"] == f"person:{sam.id}", "her Captain asks her, not the host"


def test_the_seed_file_must_name_real_people_and_one_captain_each(engine, ids):
    data = fresh_seed()
    data["teams"].append({"name": "Gamma", "type": "code", "project": "Demo", "person": "Nobody"})
    with Session(engine) as session, pytest.raises(SeedError, match="Nobody called 'Nobody'"):
        seed(session, data)

    with_a_second_person(engine)
    second = {
        "roles": [_role("Captain")],
        "agents": [{"name": "Sol", "kind": "captain", "role": "Captain", "person": "Sam"}],
    }
    with Session(engine) as session, pytest.raises(SeedError, match="one Captain for each"):
        seed(session, second)
    in_a_team = {"agents": [{"name": "Gus", "role": "Engineer", "team": "Gamma", "person": "Sam"}]}
    with Session(engine) as session, pytest.raises(SeedError, match="Put person on the team"):
        seed(session, in_a_team)
    with Session(engine) as session:  # naming the host is the same as naming nobody
        seed(session, {"teams": [{"name": "Alpha", "type": "code", "project": "Demo",
                                  "person": "Grant"}]})  # fmt: skip
        assert session.exec(select(Team).where(Team.name == "Alpha")).one().person_id is None


def test_passwords_are_kept_only_as_a_hash_and_someone_with_agents_is_not_removed(engine, ids):
    with_a_second_person(engine)
    with Session(engine) as session:
        sam = people.named(session, "Sam")
        with pytest.raises(BoardError, match="at least 8"):
            people.set_password(session, sam.id, "short")
        people.set_password(session, sam.id, "correct horse")
        stored = session.get_one(Person, sam.id).password_hash
        assert "correct horse" not in stored and stored.startswith("pbkdf2_sha256$")
        assert people.signed_in(session, "correct horse").name == "Sam"
        assert people.signed_in(session, "wrong horse") is None
        assert people.signed_in(session, "") is None
        with pytest.raises(BoardError, match="still has 1 team"):
            people.remove(session, sam.id)
        with pytest.raises(BoardError, match="office password"):
            people.set_password(session, people.host(session).id, "anything long")
        with pytest.raises(BoardError, match="cannot be removed"):
            people.remove(session, people.host(session).id)
        with pytest.raises(BoardError, match="already someone called sam"):
            people.add(session, "sam")


def test_the_host_adds_people_from_the_office_and_they_sign_in_as_themselves(api, engine, ids):
    assert api.get("/office/people").json()["people"][0]["name"] == "Grant"
    assert 'data-admin="people"' in api.get("/office").text
    new = {"name": "Sam", "password": "correct horse", "rank": 5}
    assert api.post("/office/admin/people", json=new).status_code == 401
    same = {"name": "Eve", "password": "open sesame"}
    assert api.post("/office/admin/people", json=same, headers=KEY).status_code == 409
    made = api.post("/office/admin/people", json=new, headers=KEY).json()
    assert made["name"] == "Sam"
    listed = {row["name"]: row for row in api.get("/office/people").json()["people"]}
    assert listed["Sam"]["rank"] == 5 and listed["Sam"]["can_sign_in"]
    assert "password_hash" not in listed["Sam"]

    assert api.post("/office/admin/unlock", headers=KEY).json() == {
        "ok": True, "person": "Grant", "host": True,
    }  # fmt: skip
    assert api.post("/office/admin/unlock", headers=HERS).json() == {
        "ok": True, "person": "Sam", "host": False,
    }  # fmt: skip
    assert api.post("/office/admin/unlock", headers={PASSWORD_HEADER: "nope"}).status_code == 401
    # Signed in, she runs her own work; the office itself is still the host's to change.
    refused = api.post("/office/admin/people", json={"name": "Eve"}, headers=HERS)
    assert refused.status_code == 403 and "signed in as Sam" in refused.json()["detail"]
    assert api.post("/office/admin/machine", json={"text": "80%"}, headers=HERS).status_code == 403
    assert api.post("/office/mode", json={"text": "classic"}, headers=HERS).status_code != 403

    again = api.post(f"/office/admin/people/{made['id']}/password", json={"text": "new battery"},
                     headers=KEY)  # fmt: skip
    assert again.json() == {"name": "Sam"}
    assert api.post("/office/admin/unlock", headers=HERS).status_code == 401, "the old one is dead"
    ranked = api.post(f"/office/admin/people/{made['id']}/rank", json={"rank": 9}, headers=KEY)
    assert ranked.json() == {"name": "Sam", "rank": 9}
    assert api.post(f"/office/admin/people/{made['id']}/remove", headers=KEY).json() == {
        "name": "Sam"
    }
    assert [row["name"] for row in api.get("/office/people").json()["people"]] == ["Grant"]


# --- part 2: each person's own requests, questions and inbox ---------------------------


def plan(team: str) -> str:
    brief = {"team": team, "brief": "Do it."}
    return json.dumps({"decision": "plan", "assignments": [brief], "question": "",
                       "notes": [], "team_notes": []})  # fmt: skip


def signed_in_api(engine) -> tuple[TestClient, int]:
    with_a_second_person(engine)
    with Session(engine) as session:
        sam = people.named(session, "Sam")
        people.set_password(session, sam.id, "correct horse")
        session.commit()
        return TestClient(create_app(engine, password="open sesame", owner_name="Grant")), sam.id


def test_a_request_goes_to_the_captain_of_whoever_asked_and_only_to_their_teams(harness, ids):
    api, sam = signed_in_api(harness.engine)
    assert api.post("/directives", json={"text": "Build hers"}, headers=HERS).status_code == 201
    assert api.post("/directives", json={"text": "Build his"}, headers=KEY).status_code == 201
    harness.runner.script("Sky", plan("Gamma"))
    harness.runner.script("Cap", plan("Alpha"))
    harness.runner.script("Gil", "QUESTION: which?")
    harness.runner.script("Lena", "QUESTION: which?")
    harness.drain()

    sky = harness.runner.requests_for("Sky")[0]
    assert "Build hers" in sky.prompt and "Gamma" in sky.prompt
    assert "Alpha" not in sky.prompt, "her Captain is not offered the host's teams"
    cap = harness.runner.requests_for("Cap")[0]
    assert "Build his" in cap.prompt and "Gamma" not in cap.prompt
    with Session(harness.engine) as session:
        hers, his = session.exec(select(Directive).order_by(Directive.id)).all()
        assert (hers.person_id, his.person_id) == (sam, None)
        briefs = {b.directive_id: b.team_id for b in session.exec(select(Brief))}
        gamma = session.exec(select(Team).where(Team.name == "Gamma")).one().id
        assert briefs == {hers.id: gamma, his.id: ids.alpha}


def test_a_captain_that_names_someone_elses_team_is_refused(harness, ids):
    api, _ = signed_in_api(harness.engine)
    api.post("/directives", json={"text": "Build hers"}, headers=HERS)
    harness.runner.script("Sky", plan("Alpha"))
    harness.drain()
    with Session(harness.engine) as session:
        [request] = session.exec(select(Directive)).all()
        assert request.status is PlanStatus.FAILED and "someone else's" in request.detail
        assert session.exec(select(Brief)).all() == []


def test_each_person_sees_and_settles_only_what_is_theirs(harness, ids):
    api, _ = signed_in_api(harness.engine)
    engine = harness.engine
    with Session(engine) as session:
        gus = session.exec(select(Agent).where(Agent.name == "Gus")).one()
        sky = session.exec(select(Agent).where(Agent.name == "Sky")).one()
        gamma = session.exec(select(Team).where(Team.name == "Gamma")).one().id
        board = Board(session)
        hers = board.create_task(team_id=gamma, title="Her task", created_by="owner")
        board.assign(hers.id, gus.id, actor="owner")
        his = board.create_task(team_id=ids.alpha, title="His task", created_by="owner")
        board.assign(his.id, ids.ada, actor="owner")
        for task in (hers, his):
            task.status, task.blocked_reason = TaskStatus.BLOCKED, "boom"
            session.add(task)
        her_question = ChainOfCommand(session).ask(sky, "Hers?").id
        his_question = ChainOfCommand(session).ask(session.get_one(Agent, ids.cap), "His?").id
        session.commit()
        her_task, his_task = hers.id, his.id

    mine = api.get("/office/inbox", headers=HERS).json()["waiting"]
    assert sorted(item["title"] for item in mine) == ["Her task", "Hers?"]
    yours = api.get("/office/inbox").json()["waiting"]
    assert sorted(item["title"] for item in yours) == ["His task", "His?"]
    assert api.get("/office/state").json()["summary"]["waiting_on_owner"] == 2
    assert [q["question"]["text"] for q in api.get("/inbox", headers=HERS).json()["questions"]] == [
        "Hers?"
    ]

    for path, body in (
        (f"/questions/{his_question}/answer", {"text": "x"}),
        (f"/tasks/{his_task}/cancel", {"text": ""}),
        (f"/tasks/{his_task}/retry", {}),
        ("/briefs", {"team_id": ids.alpha, "text": "x"}),
    ):
        refused = api.post(path, json=body, headers=HERS)
        assert refused.status_code == 409 and "not yours" in refused.json()["detail"], path
    assert (
        api.post(f"/questions/{her_question}/answer", json={"text": "x"}, headers=KEY).status_code
        == 409
    )

    assert (
        api.post(
            f"/questions/{her_question}/answer", json={"text": "Yes"}, headers=HERS
        ).status_code
        == 200
    )
    assert (
        api.post(f"/tasks/{her_task}/cancel", json={"text": "No need"}, headers=HERS).status_code
        == 200
    )
    assert api.get("/office/inbox", headers=HERS).json()["waiting"] == []
    decided = [entry["what"] for entry in api.get("/office/inbox", headers=HERS).json()["history"]]
    assert sorted(decided) == ["Answered: Yes", "Dropped: No need"]
    assert api.get("/office/inbox").json()["history"] == [], "none of it is in the host's record"


def test_the_lobby_gives_someone_a_company_a_captain_and_a_first_team(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", owner_name="Grant", overlay=saved))
    assert "Join the Work Force office" in api.get("/office/join").text
    assert api.get("/office/static/join.js").status_code == 200
    offered = api.get("/office/join/options").json()
    assert [t["name"] for t in offered["templates"]] == ["Alpha", "Beta"]
    assert offered["companies"] == ["Head office"] and offered["people"] == []

    kim = api.post("/office/admin/people", json={"name": "Kim", "password": "long enough"},
                   headers=KEY).json()["id"]  # fmt: skip
    setup = {"person_id": kim, "company": "Acme", "captain_name": "Nova", "team_name": "Kim Devs",
             "template_id": ids.alpha, "project_id": ids.project}  # fmt: skip
    assert api.post("/office/join", json=setup).status_code == 401
    joined = api.post("/office/join", json=setup, headers=KEY).json()
    assert (joined["person"], joined["company"], joined["captain"], joined["team"]) == (
        "Kim", "Acme", "Nova", "Kim Devs",
    )  # fmt: skip
    again = api.post("/office/join", json=setup, headers=KEY)
    assert again.status_code == 409 and "already has a Captain" in again.json()["detail"]

    rooms = {room["name"]: room for room in api.get("/office/state").json()["rooms"]}
    assert (rooms["Kim Devs"]["owner"], rooms["Kim Devs"]["company"]) == ("Kim", "Acme")
    assert (
        rooms["Kim's Captain"]["company"] == "Acme" and rooms["Alpha"]["company"] == "Head office"
    )
    assert len(rooms["Kim Devs"]["agents"]) == len(rooms["Alpha"]["agents"])
    offered = api.get("/office/join/options").json()
    assert offered["companies"] == ["Acme", "Head office"]
    assert offered["people"] == [{"id": kim, "name": "Kim", "set_up": True}]

    # It survives a re-seed: what the lobby made is kept with the office's other changes.
    text = saved.read_text()
    assert 'person = "Kim"' in text and 'kind = "captain"' in text
    with Session(engine) as session:
        seed(session, fresh_seed())
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        nova = session.exec(select(Agent).where(Agent.name == "Nova")).one()
        assert nova.person_id == kim
        assert session.exec(select(Team).where(Team.name == "Kim Devs")).one().person_id == kim


def test_someone_signed_in_sets_themselves_up_and_nobody_else(engine, ids):
    api = TestClient(create_app(engine, password="open sesame", owner_name="Grant"))
    kim = api.post("/office/admin/people", json={"name": "Kim", "password": "long enough"},
                   headers=KEY).json()["id"]  # fmt: skip
    eve = api.post("/office/admin/people", json={"name": "Eve", "password": "another long"},
                   headers=KEY).json()["id"]  # fmt: skip
    hers = {PASSWORD_HEADER: "long enough"}
    setup = {"person_id": eve, "team_name": "Mine", "template_id": ids.alpha,
             "project_id": ids.project}  # fmt: skip
    joined = api.post("/office/join", json=setup, headers=hers).json()
    assert joined["person"] == "Kim", "whoever is signed in, whatever the form says"
    with Session(engine) as session:
        assert session.exec(select(Team).where(Team.name == "Mine")).one().person_id == kim


def test_the_lobby_adds_someone_new_in_one_step_and_saves_nothing_if_any_part_is_wrong(
    engine, ids, tmp_path
):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", owner_name="Grant", overlay=saved))
    offered = api.get("/office/join/options").json()
    assert offered["suggested_captain"] and offered["personalities"]
    setup = {"name": "Kim", "password": "long enough", "rank": 3, "company": "Acme",
             "captain_name": "Cap", "team_name": "Alpha",
             "template_id": ids.alpha, "project_id": ids.project}  # fmt: skip

    # Asked step by step, each clash is named by its field before anything is written.
    check = api.post("/office/join/check", json={**setup, "new_person": True}, headers=KEY)
    assert set(check.json()["problems"]) == {"captain_name", "team_name"}
    office_key = api.post(
        "/office/join/check", json={"new_person": True, "name": "Kim", "password": "open sesame"},
        headers=KEY,
    ).json()["problems"]  # fmt: skip
    assert office_key == {"password": "That is the office password. Choose another."}

    refused = api.post("/office/join", json=setup, headers=KEY)
    assert refused.status_code == 409 and "already a team called Alpha" in refused.json()["detail"]
    assert api.get("/office/join/options").json()["people"] == [], "nobody half made"
    assert not saved.exists() or "Kim" not in saved.read_text()

    fixed = {**setup, "captain_name": "", "team_name": "Kim Devs"}
    joined = api.post("/office/join", json=fixed, headers=KEY).json()
    assert (joined["person"], joined["company"], joined["team"]) == ("Kim", "Acme", "Kim Devs")
    assert joined["captain"] == offered["suggested_captain"]
    # Their own password signs them in straight away.
    me = api.post("/office/admin/unlock", headers={PASSWORD_HEADER: "long enough"}).json()
    assert (me["person"], me["host"]) == ("Kim", False)


def test_the_rules_a_line_overrides_are_listed_so_each_can_be_removed(engine, ids):
    with Session(engine) as session:
        broad = engagement.set_rule(session, "kind:worker", "kind:lead", guidance="Broad")
        narrow = engagement.set_rule(
            session, f"agent:{ids.ada}", f"agent:{ids.lena}", guidance="Narrow"
        )
        session.commit()
        line = next(
            e for e in engagement.graph(session)["edges"] if e["from"] == f"agent:{ids.ada}"
        )
        assert line["rule"]["id"] == narrow.id
        assert [rule["id"] for rule in line["under"]] == [broad.id]
        engagement.remove_rule(session, narrow.id)
        engagement.remove_rule(session, broad.id)
        session.commit()
        line = next(
            e for e in engagement.graph(session)["edges"] if e["from"] == f"agent:{ids.ada}"
        )
        assert (line["rule"], line["under"]) == (None, [])
