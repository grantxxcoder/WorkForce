"""Rules of engagement: the lines between agents, the rule on each, and what agents are told."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import writes
from tests.test_flows import add_ready_task
from workforce import engagement
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import BoardError
from workforce.chain import ChainOfCommand
from workforce.models import Agent, EngagementRule

KEY = {PASSWORD_HEADER: "open sesame"}


@pytest.fixture
def api(engine) -> TestClient:
    return TestClient(create_app(engine, password="open sesame"))


def edge(graph: dict, agent_id: int) -> dict:
    return next(e for e in graph["edges"] if e["from"] == f"agent:{agent_id}")


def test_the_graph_is_the_chain_of_command_with_the_owner_at_the_top(engine, ids):
    with Session(engine) as session:
        graph = engagement.graph(session)

    assert graph["nodes"][0] == {
        "id": "owner", "label": "You", "role": "Owner", "kind": "owner", "team": None,
        "project": None, "level": 0, "owner": "Grant",
    }  # fmt: skip
    assert edge(graph, ids.ada)["to"] == f"agent:{ids.lena}", "a worker asks its Lead"
    assert edge(graph, ids.lena)["to"] == f"agent:{ids.cap}", "a Lead asks the Captain"
    assert edge(graph, ids.cap)["to"] == "owner", "the Captain asks the owner"
    assert all(e["locked"] and e["rule"] is None for e in graph["edges"])
    ada = next(n for n in graph["nodes"] if n["id"] == f"agent:{ids.ada}")
    assert (ada["team"], ada["project"], ada["level"]) == ("Alpha", "Demo", 3)
    assert graph["teams"] == ["Alpha", "Beta"] and graph["projects"] == ["Demo"]


def test_the_most_exact_rule_for_a_line_wins(engine, ids):
    with Session(engine) as session:
        engagement.set_rule(session, "kind:worker", "kind:lead", guidance="For every worker.")
        graph = engagement.graph(session)
        assert edge(graph, ids.ada)["rule"]["guidance"] == "For every worker."
        assert edge(graph, ids.lena)["rule"] is None, "a Lead is not a worker"

        engagement.set_rule(session, f"team:{ids.alpha}", "kind:lead", guidance="For Alpha.")
        engagement.set_rule(session, "role:Engineer", "kind:lead", guidance="For engineers.")
        assert edge(engagement.graph(session), ids.ada)["rule"]["guidance"] == "For engineers."

        engagement.set_rule(session, f"agent:{ids.ada}", f"agent:{ids.lena}", guidance="Ada only.")
        graph = engagement.graph(session)
        assert edge(graph, ids.ada)["rule"]["guidance"] == "Ada only."
        assert edge(graph, ids.bo)["rule"]["guidance"] in ("For engineers.", "For Alpha.")


def test_setting_a_rule_twice_replaces_it_and_it_can_be_removed(engine, ids):
    with Session(engine) as session:
        first = engagement.set_rule(session, "kind:lead", "kind:captain", guidance="One.")
        again = engagement.set_rule(
            session, "kind:lead", "kind:captain", guidance="Two.", check_first=["code", "notes"],
            per_day=3,
        )  # fmt: skip
        assert again.id == first.id and len(session.exec(select(EngagementRule)).all()) == 1
        assert again.check_first == ["notes", "code"], "kept in one order"
        engagement.remove_rule(session, again.id)
        assert edge(engagement.graph(session), ids.lena)["rule"] is None


@pytest.mark.parametrize(
    ("source", "target", "more"),
    [
        ("agent:999", "kind:lead", {}),
        ("role:Nobody", "kind:lead", {}),
        ("everyone", "kind:lead", {}),
        ("kind:worker", "kind:wizard", {}),
        ("kind:worker", "kind:lead", {"check_first": ["horoscope"]}),
        ("kind:worker", "kind:lead", {"per_day": -1}),
    ],
)
def test_a_rule_that_names_nothing_real_is_refused(engine, source, target, more):
    with Session(engine) as session, pytest.raises(BoardError):
        engagement.set_rule(session, source, target, **more)


def test_an_agent_is_told_its_rule_and_is_never_told_to_keep_quiet(harness, ids):
    with Session(harness.engine) as session:
        engagement.set_rule(
            session, "kind:worker", "kind:lead", check_first=["task", "code"],
            guidance="Ask about what to build, never about how git works.",
        )  # fmt: skip
        session.commit()
    harness.runner.script("Ada", writes("src/a.py"))
    add_ready_task(harness, ids.alpha, ids.ada)
    harness.drain()

    prompt = harness.runner.requests_for("Ada")[0].system_prompt
    assert "Before you ask Lena (Lead) anything:" in prompt
    assert (
        "- Look first in: the code itself, the task and everything already answered about it."
        in prompt
    )
    assert "- Ask about what to build, never about how git works." in prompt
    assert "still unsure, ask. Never guess to avoid asking." in prompt
    with Session(harness.engine) as session:
        assert engagement.guidance_for(session, session.get_one(Agent, ids.lena)) == ""


def test_a_line_shows_how_busy_it_is_and_a_question_is_never_held_back(engine, ids):
    with Session(engine) as session:
        engagement.set_rule(session, "kind:worker", "kind:lead", per_day=1)
        ada = session.get_one(Agent, ids.ada)
        for text in ("One?", "Two?"):
            ChainOfCommand(session).ask(ada, text)
        session.commit()
        line = edge(engagement.graph(session), ids.ada)
        quiet = edge(engagement.graph(session), ids.bo)

    assert (line["today"], line["week"], line["noisy"]) == (2, 2, True), "both went through"
    assert (quiet["today"], quiet["noisy"]) == (0, False)


def test_the_office_draws_the_graph_and_changing_a_rule_needs_the_password(api, ids):
    page = api.get("/office").text
    assert 'data-view="graph"' in page and 'id="graph-view"' in page
    assert api.get("/office/static/graph.js").status_code == 200
    assert len(api.get("/office/graph").json()["edges"]) == 6

    rule = {"source": "kind:worker", "target": "kind:lead", "guidance": "Read the task first."}
    assert api.post("/office/admin/graph/rules", json=rule).status_code == 401
    made = api.post("/office/admin/graph/rules", json=rule, headers=KEY).json()["id"]
    seen = edge(api.get("/office/graph").json(), ids.ada)
    assert seen["rule"]["guidance"] == "Read the task first."
    assert seen["selectors"]["from"][0] == f"agent:{ids.ada}", "most exact first"

    bad = {"source": "kind:worker", "target": "nobody"}
    assert api.post("/office/admin/graph/rules", json=bad, headers=KEY).status_code in (400, 409)
    gone = api.post(f"/office/admin/graph/rules/{made}/remove", headers=KEY)
    assert gone.json() == {"id": made}
    assert edge(api.get("/office/graph").json(), ids.ada)["rule"] is None
