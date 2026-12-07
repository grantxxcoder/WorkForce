import json

import pytest

from workforce.agents.prompts import build_system_prompt
from workforce.agents.protocol import (
    Answer,
    CaptainPlan,
    LeadPlan,
    ProtocolError,
    Reply,
    Verdict,
    WorkReport,
    read_reply,
    schema_for,
)
from workforce.memory import MemoryStore
from workforce.models import Agent, Role

MEMORY = {"notes": [], "team_notes": []}
ALL_SCHEMAS = [WorkReport, Verdict, Answer, LeadPlan, CaptainPlan]


@pytest.mark.parametrize("model", ALL_SCHEMAS)
def test_every_schema_is_strict_and_self_contained(model):
    """What the model is held to: every field required, nothing extra, no references."""
    schema = schema_for(model)
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert node["required"] == list(node["properties"])
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for item in node:
                check(item)

    check(schema)
    assert {"notes", "team_notes"} <= set(schema["properties"])  # shared by all replies
    assert issubclass(model, Reply)


def test_schemas_keep_their_field_names_and_allowed_values():
    assert schema_for(Verdict)["properties"]["decision"]["enum"] == ["approve", "changes"]
    assert schema_for(WorkReport)["properties"]["status"]["enum"] == [
        "done", "question", "package", "run",
    ]  # fmt: skip
    task = schema_for(LeadPlan)["properties"]["tasks"]["items"]
    assert list(task["properties"]) == ["title", "description", "assignee", "files"]


def test_a_structured_reply_is_validated():
    verdict = read_reply({**MEMORY, "decision": "approve", "report": "Fine."}, "", Verdict)
    assert (verdict.approved, verdict.report) == (True, "Fine.")
    report = read_reply(
        {
            "notes": ["n"],
            "team_notes": ["t"],
            "status": "done",
            "summary": "Did it.",
            "question": "",
        },
        "",
        WorkReport,
    )
    assert (report.notes, report.team_notes) == (["n"], ["t"])


def test_a_json_object_in_the_text_is_accepted_when_no_structured_reply_arrives():
    data = {**MEMORY, "decision": "escalate", "answer": "", "note": ""}
    text = f"Here:\n```json\n{json.dumps(data)}\n```"
    assert read_reply(None, text, Answer).decision == "escalate"


@pytest.mark.parametrize(
    ("model", "data", "problem"),
    [
        (Verdict, {**MEMORY, "decision": "maybe", "report": "x"}, "approve"),
        (Verdict, {**MEMORY, "decision": "changes", "report": " "}, "what must change"),
        (Verdict, {**MEMORY, "decision": "approve"}, "required"),
        (Verdict, {**MEMORY, "decision": "approve", "report": "", "extra": 1}, "Extra"),
        (
            WorkReport,
            {**MEMORY, "status": "question", "summary": "", "question": ""},
            "question is empty",
        ),
        (
            WorkReport,
            {**MEMORY, "status": "done", "summary": "", "question": ""},
            "summary is empty",
        ),
        (Answer, {**MEMORY, "decision": "answer", "answer": "", "note": ""}, "answer is empty"),
        (LeadPlan, {**MEMORY, "decision": "plan", "tasks": [], "question": ""}, "no tasks"),
        (
            CaptainPlan,
            {**MEMORY, "decision": "question", "assignments": [], "question": ""},
            "question is empty",
        ),
    ],
)
def test_replies_that_break_the_schema_are_rejected(model, data, problem):
    with pytest.raises(ProtocolError, match=problem):
        read_reply(data, "", model)


@pytest.mark.parametrize("text", ["APPROVE", "**APPROVE**", "{not json}", ""])
def test_unstructured_replies_are_rejected(text):
    with pytest.raises(ProtocolError, match="Expected a structured reply"):
        read_reply(None, text, Verdict)


def test_memory_appends_dated_notes_per_agent_and_team(tmp_path):
    memory = MemoryStore(tmp_path)
    assert memory.agent_notes("Ada") == ""
    memory.remember_for_agent("Ada", ["likes small PRs", ""], source="task:1")
    memory.remember_for_agent("Ada", ["owner wants British spelling"], source="qa:2")
    memory.remember_for_team("Alpha Team", ["use tabs"], source="brief:3")
    lines = memory.agent_notes("Ada").splitlines()
    assert [line.split(" ", 2)[2] for line in lines] == [
        "(from task:1): likes small PRs",
        "(from qa:2): owner wants British spelling",
    ]
    assert "use tabs" in memory.team_notes("Alpha Team")
    assert (tmp_path / "teams" / "alpha-team" / "notes.md").exists()


def test_memory_archives_everything_before_trimming(tmp_path):
    memory = MemoryStore(tmp_path, max_chars=300)
    for index in range(12):
        memory.remember_for_agent("Ada", [f"fact number {index} " + "x" * 20], source="t")

    notes = memory.agent_notes("Ada")
    assert len(notes) <= 300
    assert "fact number 11" in notes and "fact number 0 " not in notes
    assert notes.startswith("(Older notes archived")

    archives = sorted((tmp_path / "agents" / "ada" / "archive").glob("*.md"))
    assert archives, "nothing was archived"
    everything = "".join(path.read_text() for path in archives) + notes
    assert all(f"fact number {index} " in everything for index in range(12))


def test_notes_are_limited_to_two_short_ones_per_run(tmp_path):
    memory = MemoryStore(tmp_path)
    memory.remember_for_agent("Ada", ["one\nline", "two " + "x" * 400, "three"], source="task:1")
    lines = memory.agent_notes("Ada").splitlines()
    assert len(lines) == 2 and lines[0].endswith("one line")
    assert len(lines[1].split("): ", 1)[1]) == 300


def test_notes_can_be_listed_shown_and_cleared_with_a_copy_kept(tmp_path):
    memory = MemoryStore(tmp_path)
    memory.remember_for_agent("Atlas", ["base commit 3f9a1c2 has an app folder"], source="q:6")
    memory.remember_for_team("Alpha", ["use tabs"], source="brief:1")
    assert [(group, name) for group, name, _ in memory.files()] == [
        ("agents", "atlas"),
        ("teams", "alpha"),
    ]
    assert "3f9a1c2" in memory.show("agents", "Atlas")

    assert memory.clear("agents", "Atlas") is True
    assert memory.agent_notes("Atlas") == ""
    assert memory.clear("agents", "Atlas") is False
    (archive,) = (tmp_path / "agents" / "atlas" / "archive").glob("*.md")
    assert "3f9a1c2" in archive.read_text()
    assert memory.team_notes("Alpha") != ""


def test_notes_reach_an_agent_marked_as_unverified():
    """Seen live: an invented 'fact' was noted, then quoted back later as 'my earlier record'."""
    role = Role(name="Captain", purpose="P.", instructions="I.", model="m")
    agent = Agent(name="Atlas", role_id=1)
    with_notes = build_system_prompt(agent, role, agent_notes="- a note", team_notes="")
    without = build_system_prompt(agent, role, agent_notes="", team_notes="")
    assert "have not been checked" in with_notes and "always wins over a note" in with_notes
    assert "have not been checked" not in without
    assert "Never note what a repository contains" in without


def test_every_agent_is_told_how_the_workplace_runs():
    """Without this, Leads ask for git commands and workers wait for a shell they never get."""
    role = Role(name="Engineer", purpose="Build.", instructions="Carefully.", model="m")
    prompt = build_system_prompt(
        Agent(name="Ada", role_id=1, team_id=1), role, agent_notes="", team_notes=""
    )
    assert "Nobody has a shell or git" in prompt
    assert "opens one pull request" in prompt
    assert prompt.startswith("You are the team's Engineer. You are known by your role")
    assert "Ada" not in prompt


def test_agents_are_told_their_tools_and_not_to_invent_findings():
    """Seen live: a Captain with no tools reported commits and command output it never saw."""

    def prompt_for(tools: list[str]) -> str:
        role = Role(name="R", purpose="P.", instructions="I.", model="m", allowed_tools=tools)
        return build_system_prompt(Agent(name="A", role_id=1), role, agent_notes="", team_notes="")

    assert "You have no tools." in prompt_for([])
    assert "Your only tools are: Read, Grep." in prompt_for(["Read", "Grep"])
    assert "Never describe a check, command, file, commit or result" in prompt_for([])
    assert "Always reply in the required structured format" in prompt_for([])
