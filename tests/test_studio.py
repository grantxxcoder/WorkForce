"""The Studio: each workspace's own looks for its roles, and its own office look."""

from fastapi.testclient import TestClient
from sqlmodel import Session

from workforce import looks, workspaces
from workforce.api.app import PASSWORD_HEADER, WORKSPACE_HEADER, create_app
from workforce.office import office_mode, set_mode
from workforce.staffing import Overlay

HOST = {PASSWORD_HEADER: "open sesame"}


def test_a_roles_look_is_checked_and_kept_per_workspace(engine, ids):
    with Session(engine) as session:
        space, _, _ = workspaces.create(session, Overlay(None), name="Personal", credential="P")
        session.commit()
        space_id = space.id
    api = TestClient(create_app(engine, password="open sesame"))
    there = {**HOST, WORKSPACE_HEADER: str(space_id)}

    look = {"shirt": "#DA77F2", "hat": "beanie", "glasses": True, "skin": "#b07a4f"}
    saved = api.post("/office/admin/looks", headers=there, json={"role": "Engineer", "look": look})
    assert saved.json()["look"] == {**look, "shirt": "#da77f2"}
    assert (
        api.post("/office/admin/looks", json={"role": "Engineer", "look": look}).status_code == 401
    )

    seen = api.get("/office/state", headers={WORKSPACE_HEADER: str(space_id)}).json()["looks"]
    assert seen["Engineer"]["hat"] == "beanie"
    assert api.get("/office/state").json()["looks"] == {}, "the main workspace is untouched"

    for bad in ({"shirt": "pink"}, {"hat": "crown"}, {"style": "mohawk"}, {"cape": True}):
        reply = api.post(
            "/office/admin/looks", headers=there, json={"role": "Engineer", "look": bad}
        )
        assert reply.status_code == 409, bad
    nobody = api.post("/office/admin/looks", headers=there, json={"role": "Wizard", "look": {}})
    assert nobody.status_code == 409

    api.post("/office/admin/looks", headers=there, json={"role": "Engineer", "look": {}})
    assert api.get("/office/state", headers={WORKSPACE_HEADER: str(space_id)}).json()["looks"] == {}


def test_each_workspace_has_its_own_office_look(engine):
    with Session(engine) as session:
        space, _, _ = workspaces.create(session, Overlay(None), name="Personal", credential="P")
        set_mode(session, "smart-operator")
        assert office_mode(session, space.id) == "smart-operator", "the main one's until chosen"
        set_mode(session, "default", space.id)
        assert (office_mode(session), office_mode(session, space.id)) == (
            "smart-operator",
            "default",
        )
        looks.set_look(session, space.id, "Engineer", {"glasses": "yes"})
        assert looks.looks(session, space.id)["Engineer"] == {"glasses": True}
