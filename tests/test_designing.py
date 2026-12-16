"""The Architect: thinks a project through with the owner, reads, and never writes."""

import json

import pytest
from sqlmodel import Session, select

from tests.conftest import _role
from workforce.chat.commands import OwnerCommands
from workforce.github.client import GitHubClient
from workforce.labels import format_label
from workforce.models import (
    Agent,
    AgentKind,
    ChatMessage,
    ChatStatus,
    Directive,
    Project,
    Role,
    Transcript,
)
from workforce.office import office_state
from workforce.seed import SeedError, seed
from workforce.workflows import designing
from workforce.workflows.designing import Designing

ARCHITECT = {
    "roles": [
        _role("Architect", allowed_tools=["Read", "Glob", "Grep"], model="biggest-model")
        | {"task_budget_usd": 2.0}
    ],
    "agents": [{"name": "Wren", "kind": "architect", "role": "Architect", "personality": "Exact."}],
}


def says(message: str, **more) -> str:
    return json.dumps({"message": message, "notes": [], "team_notes": [], **more})


@pytest.fixture
def studio(harness):
    with Session(harness.engine) as session:
        seed(session, json.loads(json.dumps(ARCHITECT)))
        session.commit()
    return harness


def tell(harness, text: str) -> str:
    with Session(harness.engine) as session:
        said = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle(text)
        session.commit()
    harness.drain()
    return said


def chats(harness) -> list[ChatMessage]:
    with Session(harness.engine) as session:
        return list(session.exec(select(ChatMessage).order_by(ChatMessage.id)))


def test_a_message_opening_with_its_name_goes_to_the_architect_who_reads_and_replies(studio):
    studio.runner.script("Wren", says("The board has one table; a second view is cheap."))

    assert tell(studio, "Wren, how hard is a second board view?") == ""

    [chat] = chats(studio)
    assert chat.status is ChatStatus.ANSWERED and chat.reply.startswith("The board has one")
    [request] = studio.runner.requests_for("Wren")
    assert request.model == "biggest-model", "its own model, not the cheaper chat model"
    assert request.allowed_tools == ["Read", "Glob", "Grep"] and request.write_scope == []
    assert request.budget_usd == 2.0
    assert "thinking through Demo with you" in request.prompt
    assert "docs/plans/" in request.prompt and "You change nothing" in request.prompt
    assert studio.runner.order == ["Wren"], "the Captain is not asked as well"


def test_a_plan_waits_for_his_go_ahead_and_then_goes_to_the_captain(studio):
    studio.runner.script(
        "Wren",
        says("Three steps: the table, the route, the page. Shall I hand it on?"),
        says("Done.", action="handoff", plan="Goal: a second board view.\n1. models.py ..."),
    )
    asks = {"decision": "question", "question": "Which?", "assignments": []}
    studio.runner.script("Cap", json.dumps(asks | {"notes": [], "team_notes": []}))

    tell(studio, "Wren, plan a second board view")
    with Session(studio.engine) as session:
        assert session.exec(select(Directive)).all() == [], "nothing starts on a plan alone"

    tell(studio, "Wren, yes go ahead")
    with Session(studio.engine) as session:
        [directive] = session.exec(select(Directive)).all()
    assert directive.text.startswith("Goal: a second board view.")
    assert chats(studio)[-1].reply == f"Done.\n(Handed to the Captain as request {directive.id}.)"
    second = studio.runner.requests_for("Wren")[1]
    assert "plan a second board view" in second.prompt, "the conversation so far is carried"
    assert "Three steps" in second.prompt


def test_a_handoff_without_a_plan_is_not_a_reply(studio):
    studio.runner.script("Wren", says("On it.", action="handoff"))
    tell(studio, "Wren, go")
    assert chats(studio)[0].status is ChatStatus.FAILED
    with Session(studio.engine) as session:
        assert session.exec(select(Directive)).all() == []


def test_one_conversation_is_capped_and_a_fresh_one_starts_the_count_again(studio):
    cap = next(w for w in studio.dispatcher._workflows if isinstance(w, Designing))
    cap._cap = 1.0
    with Session(studio.engine) as session:
        wren = designing.architect_of(session)
        session.add(Transcript(agent_id=wren.id, agent_label="x", about="design:0", prompt="p",
                               reply="r", ok=True, cost_usd=0.9))  # fmt: skip
        session.commit()

    tell(studio, "Wren, and the factory?")
    assert "reached its limit of $1.00" in chats(studio)[0].reply
    assert studio.runner.calls == [], "nothing is spent past the cap"

    assert tell(studio, "/architect new").startswith("A fresh conversation with Wren")
    studio.runner.script("Wren", says("The factory is one queue."))
    tell(studio, "Wren, and the factory?")
    assert chats(studio)[-1].reply == "The factory is one queue."
    assert studio.runner.requests_for("Wren")[0].budget_usd == 1.0, "never more than what is left"
    assert "The conversation so far" not in studio.runner.requests_for("Wren")[0].prompt


def test_it_looks_at_the_project_he_names_and_remembers_it(studio):
    with Session(studio.engine) as session:
        session.add(Project(name="Rocket", repo_owner="acme", repo_name="demo"))
        session.commit()
    studio.runner.script("Wren", says("a"), says("b"), says("c"))

    tell(studio, "Wren, what is in here?")
    tell(studio, "Wren, now look at Rocket")
    tell(studio, "Wren, and its tests?")

    prompts = [request.prompt for request in studio.runner.requests_for("Wren")]
    assert "thinking through Demo" in prompts[0]
    assert "thinking through Rocket" in prompts[1] and "thinking through Rocket" in prompts[2]


def test_the_architect_has_a_name_no_team_and_sits_with_the_captain(studio):
    with Session(studio.engine) as session:
        wren = designing.architect_of(session)
        role = session.get_one(Role, wren.role_id)
        assert format_label(wren, role) == "Wren (Architect)" and wren.team_id is None
        head_office = office_state(session)["rooms"][0]
        said = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle("/leads")
    assert [a["kind"] for a in head_office["agents"]] == ["captain", "architect"]
    assert "Wren: the Architect" in said


def test_there_is_one_architect_and_it_has_no_team(studio):
    second = json.loads(json.dumps(ARCHITECT))
    second["agents"] = [{"name": "Gaudi", "kind": "architect", "role": "Architect"}]
    with Session(studio.engine) as session, pytest.raises(SeedError, match="only one Architect"):
        seed(session, second)
    on_a_team = json.loads(json.dumps(ARCHITECT))
    on_a_team["agents"][0]["team"] = "Alpha"
    with Session(studio.engine) as session, pytest.raises(SeedError, match="have no team"):
        seed(session, on_a_team)


def test_without_an_architect_the_command_says_how_to_add_one(harness):
    assert 'kind = "architect"' in tell(harness, "/architect")
    assert AgentKind.ARCHITECT not in {a.kind for a in _agents(harness)}


def _agents(harness) -> list[Agent]:
    with Session(harness.engine) as session:
        return list(session.exec(select(Agent)))
