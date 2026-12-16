"""People: the host, anyone he adds, and which teams and agents are whose."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import _role, fresh_seed
from workforce import engagement, people
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import BoardError
from workforce.chain import ChainOfCommand
from workforce.models import Agent, Person, Team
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
    # Signed in, she still cannot change the host's office.
    refused = api.post("/directives", json={"text": "x"}, headers=HERS)
    assert refused.status_code == 403 and "signed in as Sam" in refused.json()["detail"]
    assert api.post("/office/admin/people", json={"name": "Eve"}, headers=HERS).status_code == 403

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
