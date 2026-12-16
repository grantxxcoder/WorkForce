"""The Notifications view: one list of what waits on the owner, and what he has decided."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.test_chat import ask_owner, get, make_task
from workforce import inbox
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.chat.commands import OwnerCommands
from workforce.github.client import GitHubClient
from workforce.models import (
    Agent,
    Brief,
    CoachDrill,
    Directive,
    DrillTarget,
    Incident,
    PackageRequest,
    PackageStatus,
    PlanStatus,
    Retraining,
    RetrainingStatus,
    Task,
)
from workforce.models import TaskStatus as S
from workforce.office import office_state
from workforce.owner import OwnerDesk
from workforce.packages import service as packages

KEY = {PASSWORD_HEADER: "open sesame"}


@pytest.fixture
def api(engine) -> TestClient:
    return TestClient(create_app(engine, password="open sesame"))


def a_bit_of_everything(engine, ids) -> dict[str, int]:
    made = {
        "question": ask_owner(engine, ids),
        "signoff": make_task(engine, ids),
        "blocked": make_task(engine, ids, status=S.BLOCKED),
    }
    with Session(engine) as session:
        failed = Directive(text="Build the moon", status=PlanStatus.FAILED, detail="Too vague")
        brief = Brief(team_id=ids.alpha, text="Paint it", status=PlanStatus.FAILED,
                      detail="No painter", created_by="owner")  # fmt: skip
        session.add_all([failed, brief])
        asked = packages.open_request(
            session, session.get_one(Agent, ids.cap), session.get_one(Task, made["signoff"]),
            name="left-pad", version="1.3.0", reason="Padding", dev=False, facts="WARNING: old",
        )  # fmt: skip
        session.commit()
        made |= {"failed_request": failed.id, "failed_brief": brief.id, "package": asked.id}
    return made


def test_everything_waiting_is_one_list_in_the_order_that_stops_work_first(engine, ids):
    made = a_bit_of_everything(engine, ids)
    with Session(engine) as session:
        items = inbox.waiting(session)
        counted = office_state(session)["summary"]["waiting_on_owner"]

    assert [item["kind"] for item in items] == [
        "question", "package", "signoff", "blocked", "failed_request", "failed_brief",
    ]  # fmt: skip
    assert {item["kind"]: item["id"] for item in items} == made
    assert counted == len(items) == 6, "the number on the menu counts the same list"
    by_kind = {item["kind"]: item for item in items}
    assert by_kind["question"]["title"] == "Which language?"
    assert by_kind["package"]["title"] == "Add left-pad@1.3.0?"
    assert by_kind["package"]["why"] == "Padding" and "WARNING" in by_kind["package"]["facts"]
    assert by_kind["signoff"]["project"] == "Demo" and by_kind["signoff"]["link"]
    assert by_kind["blocked"]["why"] == "boom"
    assert by_kind["failed_request"]["why"] == "Too vague"
    assert by_kind["failed_brief"]["project"] == "Demo"


def test_an_agent_stuck_on_a_drill_waits_in_the_list_too(engine, ids):
    with Session(engine) as session:
        incident = Incident(agent_id=ids.ada, agent_label="x", kind="scope", detail="d")
        session.add(incident)
        session.flush()
        drill = CoachDrill(key="scope", incident_id=incident.id, target=DrillTarget.WORKER,
                           title="Stay in scope", lesson="l", situation="s")  # fmt: skip
        session.add(drill)
        session.flush()
        stuck = Retraining(drill_id=drill.id, agent_id=ids.ada, rounds=3, detail="Edited src again")
        stuck.status = RetrainingStatus.FAILED
        session.add(stuck)
        session.commit()
        [item] = inbox.waiting(session)
        said = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle("/inbox")
        counted = office_state(session)["summary"]["waiting_on_owner"]
    assert item["kind"] == "training" and item["why"] == "Edited src again"
    assert item["title"] == "Still failing the drill: Stay in scope"
    # The header's count, the Notifications view and chat's inbox all tell of the same things.
    assert counted == 1
    assert said == f"Stuck in training: {item['who']}, {item['title']}: Edited src again"


def test_what_is_settled_leaves_the_list_and_joins_the_record(engine, ids):
    made = a_bit_of_everything(engine, ids)
    with Session(engine) as session:
        desk = OwnerDesk(session)
        desk.answer(made["question"], "Python")
        desk.request_changes(made["signoff"], "Add a test")
        desk.cancel(made["blocked"], "Not needed")
        session.commit()
        left = [item["kind"] for item in inbox.waiting(session)]
        record = [entry["what"] for entry in inbox.decided(session)]

    assert left == ["package", "failed_request", "failed_brief"]
    assert sorted(record) == ["Answered: Python", "Dropped: Not needed", "Sent back: Add a test"]


def test_the_office_gets_the_list_and_every_answer_needs_the_password(api, engine, ids):
    made = a_bit_of_everything(engine, ids)
    page = api.get("/office").text
    assert 'data-view="inbox"' in page and 'id="inbox-view"' in page
    assert api.get("/office/static/inbox.js").status_code == 200
    seen = api.get("/office/inbox").json()
    assert len(seen["waiting"]) == 6 and seen["history"] == []
    assert seen["kinds"]["signoff"] == "To sign off"

    replan = f"/office/admin/requests/{made['failed_request']}/replan"
    assert api.post(replan).status_code == 401
    assert api.post(replan, headers=KEY).json() == {"request": made["failed_request"]}
    assert get(engine, Directive, made["failed_request"]).status is PlanStatus.OPEN

    brief = f"/office/admin/briefs/{made['failed_brief']}/replan"
    assert api.post(brief, headers=KEY).status_code == 200
    assert get(engine, Brief, made["failed_brief"]).status is PlanStatus.OPEN

    package = f"/office/admin/packages/{made['package']}"
    refused = api.post(f"{package}/reject", json={"text": " "}, headers=KEY)
    assert refused.status_code == 422 and "Say why" in refused.json()["detail"]
    assert api.post(f"{package}/reject", json={"text": "Use padStart"}, headers=KEY).json() == {
        "package": "left-pad@1.3.0"
    }
    assert get(engine, PackageRequest, made["package"]).status is PackageStatus.REJECTED
    assert api.post(f"{package}/sideways", json={}, headers=KEY).status_code == 404

    left = [item["kind"] for item in api.get("/office/inbox").json()["waiting"]]
    assert left == ["question", "signoff", "blocked"]


def test_a_request_can_be_withdrawn_from_the_office(api, engine, ids):
    with Session(engine) as session:
        failed = Directive(text="Build the moon", status=PlanStatus.FAILED, detail="Too vague")
        session.add(failed)
        session.commit()
        number = failed.id
    assert api.post(f"/office/admin/requests/{number}/withdraw", headers=KEY).status_code == 200
    assert api.get("/office/inbox").json()["waiting"] == []
