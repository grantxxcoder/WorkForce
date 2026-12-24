"""How a request comes in: who receives it, and what happens before work starts."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from workforce import intake
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import BoardError
from workforce.inbox import waiting
from workforce.models import Brief, Notification, PlanStatus, Task, TaskStatus
from workforce.owner import OwnerDesk

S = TaskStatus
KEY = {PASSWORD_HEADER: "open sesame"}
A, P, Y, H = (intake._core(kind) for kind in (intake.ARRIVES, intake.PLAN, intake.APPROVE,
                                               intake.ASSIGN))  # fmt: skip


def plan(*tasks, files=None):
    return json.dumps({"tasks": [
        {"title": title, "description": f"Do: {title}", "assignee": who,
         "files": files or [f"src/{title.split()[-1].lower()}.py"]}
        for title, who in tasks
    ]})  # fmt: skip


def set_path(engine, ids, *rows, to=None):
    with Session(engine) as session:
        intake.set_team_path(session, ids.alpha, list(rows))
        if to is not None:
            intake.set_workspace(session, None, to=to)
        session.commit()


def brief(harness, ids, text="Add a greeting", urgent=False) -> int:
    with Session(harness.engine) as session:
        made = OwnerDesk(session).brief_team(ids.alpha, text)
        made.urgent = urgent
        session.commit()
        return made.id


def tasks_of(harness, brief_id):
    with Session(harness.engine) as session:
        return list(session.exec(select(Task).where(Task.brief_id == brief_id).order_by(Task.id)))


def test_someone_looks_at_a_request_before_the_lead_plans_it(harness, ids):
    look = {"kind": "advise", "role": "QA", "does": "Say what could break."}
    set_path(harness.engine, ids, A, look, P, Y, H)
    harness.runner.script("Quinn", "The login page shares this code.", "APPROVE")
    harness.runner.script("Lena", plan(("Add greeting", "Ada")), "APPROVE")
    harness.runner.script("Ada", "Added it.")
    brief_id = brief(harness, ids)
    harness.drain()

    assert harness.runner.order[:2] == ["Quinn", "Lena"]
    lena = harness.runner.requests_for("Lena")[0].prompt
    assert "these looked at the request" in lena and "QA: The login page shares" in lena
    assert "Say what could break." in harness.runner.requests_for("Quinn")[0].prompt
    with Session(harness.engine) as session:
        assert session.get_one(Brief, brief_id).notes[0]["role"] == "QA"


def test_a_plan_can_be_capped_and_tasks_given_to_whoever_is_least_busy(harness, ids):
    set_path(harness.engine, ids, A, {**P, "max_tasks": 2}, Y, {**H, "how": "least_busy"})
    too_many = plan(("Add one", "Ada"), ("Add two", "Ada"), ("Add three", "Ada"))
    harness.runner.script("Lena", too_many, plan(("Add one", "Ada"), ("Add two", "Ada")))
    brief_id = brief(harness, ids)
    harness.drain(until=lambda: len(tasks_of(harness, brief_id)) == 2)

    first, again = (r.prompt for r in harness.runner.requests_for("Lena")[:2])
    assert "Plan at most 2 tasks." in first and "this team plans at most 2" in again
    with Session(harness.engine) as session:
        owners = [
            t.assignee_id for t in session.exec(select(Task).where(Task.brief_id == brief_id))
        ]
    assert sorted(owners) == sorted([ids.ada, ids.bo]), "spread, not both to whom the Lead named"


def test_a_plan_can_wait_for_your_yes_and_be_sent_back(harness, ids):
    set_path(harness.engine, ids, A, P, {**Y, "on": True, "when": {"if": "many_tasks",
                                                                     "value": "1"}}, H)  # fmt: skip
    harness.runner.script(
        "Lena",
        plan(("Add one", "Ada"), ("Add two", "Bo")),
        plan(("Add all", "Ada")),
    )
    brief_id = brief(harness, ids)
    harness.drain(until=lambda: bool(tasks_of(harness, brief_id)))

    with Session(harness.engine) as session:
        made = session.get_one(Brief, brief_id)
        assert made.status is PlanStatus.AWAITING_APPROVAL
        assert {t.status for t in tasks_of(harness, brief_id)} == {S.BACKLOG}
        told = session.exec(select(Notification)).all()
        assert any(f"/plan-ok {brief_id}" in note.text for note in told)
        [item] = [i for i in waiting(session) if i["kind"] == "plan"]
        assert "Add one" in item["why"] and "2 task(s)" in item["about"]
        OwnerDesk(session).redo_plan(brief_id, "One task is enough")
        session.commit()
    harness.drain(until=lambda: len(tasks_of(harness, brief_id)) == 3)

    assert "One task is enough" in harness.runner.requests_for("Lena")[1].prompt
    statuses = [t.status for t in tasks_of(harness, brief_id)]
    assert statuses == [S.CANCELLED, S.CANCELLED, S.READY], "one task: no approval needed"
    with Session(harness.engine) as session:
        assert session.get_one(Brief, brief_id).status is PlanStatus.PLANNED


def test_approving_a_plan_starts_its_tasks(harness, ids):
    set_path(harness.engine, ids, A, P, {**Y, "on": True}, H)
    harness.runner.script("Lena", plan(("Add greeting", "Ada")))
    brief_id = brief(harness, ids)
    harness.drain(until=lambda: bool(tasks_of(harness, brief_id)))
    with Session(harness.engine) as session:
        with pytest.raises(BoardError, match="Say what"):
            OwnerDesk(session).redo_plan(brief_id, " ")
        assert len(OwnerDesk(session).approve_plan(brief_id)) == 1
        session.commit()
    assert tasks_of(harness, brief_id)[0].status is S.READY
    with Session(harness.engine) as session, pytest.raises(BoardError, match="no plan waiting"):
        OwnerDesk(session).approve_plan(brief_id)


def test_requests_can_go_straight_to_a_team_without_the_captain(harness, ids):
    set_path(harness.engine, ids, A, P, Y, H, to=ids.alpha)
    harness.runner.script("Lena", plan(("Add greeting", "Ada")))
    with Session(harness.engine) as session:
        OwnerDesk(session).direct("We need a greeting")
        session.commit()
    harness.drain(until=lambda: bool(harness.runner.order))
    assert harness.runner.order[0] == "Lena", "the Captain is not asked"
    with Session(harness.engine) as session:
        made = session.exec(select(Brief)).one()
        assert made.text == "We need a greeting" and made.team_id == ids.alpha


def test_a_path_is_checked(engine, ids):
    look = {"kind": "advise", "role": "QA", "does": "Look."}
    with Session(engine) as session:
        for rows, said in [
            ([A, P, H], "exactly one"),
            ([P, A, Y, H], "first"),
            ([A, Y, P, H], "after the Lead"),
            ([A, P, look, Y, H], "only before"),
            ([A, {**look, "role": "Nobody"}, P, Y, H], "no role called"),
            ([A, {**look, "does": ""}, P, Y, H], "Say what"),
            ([A, *[look] * (intake.MAX_ADVISERS + 1), P, Y, H], "At most"),
            ([A, {**P, "max_tasks": 50}, Y, H], "0 \\(any\\) to 20"),
            ([A, P, Y, {**H, "how": "random"}], "handed out"),
            ([A, {**look, "when": {"if": "many_tasks", "value": "2"}}, P, Y, H], "does not fit"),
            ([A, P, {**Y, "when": {"if": "long", "value": "x"}}, H], "whole number"),
        ]:
            with pytest.raises(BoardError, match=said):
                intake.clean_path(session, rows)
        with pytest.raises(BoardError, match="this workspace"):
            intake.set_workspace(session, 999, to=ids.alpha)


def test_the_office_edits_how_requests_come_in(engine, ids):
    api = TestClient(create_app(engine, password="open sesame"))
    seen = api.get("/office/intake").json()
    assert seen["receiver"] == "captain" and [r["kind"] for r in seen["default"]] == [
        "arrives", "plan", "approve", "assign"]  # fmt: skip
    look = {"kind": "advise", "role": "QA", "does": "Look for risks."}
    changed = api.post("/office/admin/intake/default", headers=KEY,
                       json={"path": [A, look, P, Y, H], "receiver": ids.alpha})  # fmt: skip
    assert changed.status_code == 200
    seen = api.get("/office/intake").json()
    assert seen["receiver"] == ids.alpha
    alpha = next(t for t in seen["teams"] if t["team"] == "Alpha")
    assert not alpha["own"] and alpha["path"][1]["does"] == "Look for risks."

    own = api.post(f"/office/admin/teams/{ids.alpha}/intake", headers=KEY,
                   json={"path": [A, P, {**Y, "on": True}, H]})  # fmt: skip
    assert own.json()["own"] and own.json()["path"][2]["on"] is True
    back = api.post(f"/office/admin/teams/{ids.alpha}/intake", headers=KEY, json={"path": None})
    assert not back.json()["own"]
    api.post("/office/admin/intake/default", headers=KEY, json={"receiver": "captain"})
    assert api.get("/office/intake").json()["receiver"] == "captain"
