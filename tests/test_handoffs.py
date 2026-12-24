"""Who hands work to whom, and the Rules of engagement drawing the same lines as Flows."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import _role
from workforce import asking, engagement, handoffs, staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import BoardError
from workforce.models import Directive, PlanStatus, Task, Team
from workforce.owner import OwnerDesk
from workforce.routing import _workers
from workforce.seed import seed
from workforce.workflows.planning import _describe_teams

KEY = {PASSWORD_HEADER: "open sesame"}


def with_documenter(engine, ids):
    with Session(engine) as session:
        alpha = session.get_one(Team, ids.alpha)
        alpha.max_agents = 8
        session.add(alpha)
        session.commit()
        seed(session, {
            "roles": [_role("Documenter", allowed_tools=["Read", "Edit"], write_scope=["docs/*"])],
            "agents": [{"name": "Dot", "role": "Documenter", "team": "Alpha"}],
        })  # fmt: skip
        session.commit()


def test_a_lead_gives_tasks_only_to_the_roles_on_its_list(harness, ids):
    with_documenter(harness.engine, ids)
    with Session(harness.engine) as session:
        everyone = {w.agent.name for w in _workers(session, ids.alpha)}
        assert everyone == {"Ada", "Bo", "Dot"}
        handoffs.set_team(session, ids.alpha, ["Engineer"])
        session.commit()
        assert {w.agent.name for w in _workers(session, ids.alpha)} == {"Ada", "Bo"}

    to_dot = json.dumps({"tasks": [{"title": "Docs", "description": "x", "assignee": "Dot"}]})
    harness.runner.script("Lena", to_dot, to_dot)
    with Session(harness.engine) as session:
        brief = OwnerDesk(session).brief_team(ids.alpha, "Write the docs")
        session.commit()
        brief_id = brief.id
    harness.drain()
    assert "gives tasks only to: Engineer" in harness.runner.requests_for("Lena")[1].prompt
    with Session(harness.engine) as session:
        assert not session.exec(select(Task).where(Task.brief_id == brief_id)).all()


def test_the_captain_gives_requests_only_to_the_teams_on_its_list(harness, ids):
    with Session(harness.engine) as session:
        handoffs.set_workspace(session, None, captain_briefs=[ids.alpha])
        session.commit()
        assert "Alpha" in _describe_teams(session) and "Beta" not in _describe_teams(session)
    harness.runner.script("Cap", '{"assignments": [{"team": "Beta", "brief": "Do it"}]}')
    with Session(harness.engine) as session:
        OwnerDesk(session).direct("Do something")
        session.commit()
    harness.drain()
    with Session(harness.engine) as session:
        directive = session.exec(select(Directive)).one()
        assert directive.status is PlanStatus.FAILED and "may not give requests" in directive.detail


def test_lists_are_checked(engine, ids):
    with Session(engine) as session:
        with pytest.raises(BoardError, match="no role called"):
            handoffs.set_team(session, ids.alpha, ["Wizard"])
        with pytest.raises(BoardError, match="at least one team"):
            handoffs.set_workspace(session, None, captain_briefs=[])
        with pytest.raises(BoardError, match="this workspace"):
            handoffs.set_workspace(session, 999, captain_briefs=[ids.alpha])
        assert handoffs.set_team(session, ids.alpha, ["anyone", "QA"]).handoffs == {
            "lead_gives_to": ["anyone"]
        }


def test_the_rules_of_engagement_draw_the_flows_lines(engine, ids):
    with Session(engine) as session:
        drawn = engagement.graph(session)
        ada = next(e for e in drawn["edges"] if e["from"] == f"agent:{ids.ada}")
        assert ada["to"] == f"agent:{ids.lena}"
        assert drawn["paths"]["Alpha"]["task"][0]["kind"] == "work"

        no_lead = {**asking._core(asking.LEAD), "on": False}
        asking.set_team_path(session, ids.alpha, [no_lead, asking._core(asking.CAPTAIN),
                                                  asking._core(asking.YOU)])  # fmt: skip
        handoffs.set_team(session, ids.alpha, ["Engineer"])
        session.commit()
        drawn = engagement.graph(session)
        ada = next(e for e in drawn["edges"] if e["from"] == f"agent:{ids.ada}")
        assert ada["to"] == f"agent:{ids.cap}", "the line follows the team's question list"
        assert drawn["paths"]["Alpha"]["handoffs"]["lead_gives_to"] == ["Engineer"]


def test_the_office_edits_who_hands_work_to_whom(engine, ids):
    api = TestClient(create_app(engine, password="open sesame"))
    seen = api.get("/office/handoffs").json()
    assert seen["captain_briefs"] == "every" and seen["lead_gives_to"] == ["anyone"]
    assert "Engineer" in seen["roles"] and "QA" not in seen["roles"], "reviewers take no tasks"
    api.post("/office/admin/handoffs/default", headers=KEY,
             json={"captain_briefs": [ids.alpha], "lead_gives_to": ["Engineer"]})  # fmt: skip
    seen = api.get("/office/handoffs").json()
    alpha = next(t for t in seen["teams"] if t["team"] == "Alpha")
    beta = next(t for t in seen["teams"] if t["team"] == "Beta")
    assert alpha["briefed"] and not beta["briefed"] and alpha["lead_gives_to"] == ["Engineer"]
    own = api.post(f"/office/admin/teams/{ids.alpha}/handoffs", headers=KEY,
                   json={"lead_gives_to": ["anyone"]}).json()  # fmt: skip
    assert own["own"] and own["lead_gives_to"] == ["anyone"]
    back = api.post(f"/office/admin/teams/{ids.alpha}/handoffs", headers=KEY,
                    json={"lead_gives_to": None}).json()  # fmt: skip
    assert not back["own"] and back["lead_gives_to"] == ["Engineer"]


def test_a_default_is_saved_only_into_the_workspace_it_was_read_from(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    flows = api.get("/office/flows").json()["default"]
    for url, body in [
        ("/office/admin/flows/default", {"path": flows}),
        ("/office/admin/intake/default", {"receiver": "captain"}),
        ("/office/admin/asking/default", {"path": api.get("/office/asking").json()["default"]}),
        ("/office/admin/handoffs/default", {"lead_gives_to": ["Engineer"]}),
    ]:
        wrong = api.post(url, headers=KEY, json={**body, "for_workspace": "7"})
        assert wrong.status_code == 409 and "switched workspace" in wrong.json()["detail"], url
        right = api.post(url, headers=KEY, json={**body, "for_workspace": ""})
        assert right.status_code == 200, url
    # And each is kept with the office's changes, for a re-seed.
    kept = {row["prefix"] for row in staffing.Overlay(saved).read()["workspace_settings"]}
    assert kept == {"flow", "intake", "asking", "handoffs"}
