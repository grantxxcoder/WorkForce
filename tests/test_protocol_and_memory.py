import pytest

from workforce.agents.prompts import build_system_prompt
from workforce.agents.protocol import (
    CaptainPlan,
    LeadPlan,
    ProtocolError,
    Reply,
    extract_question,
    parse_json,
    parse_reply,
    parse_verdict,
    split_notes,
)
from workforce.memory import MemoryStore
from workforce.models import Agent, Role


def test_notes_are_split_from_the_reply():
    body, notes = split_notes("Done.\nNOTE: tests live in tests/\n  TEAM NOTE: use tabs\nBye.")
    assert body == "Done.\nBye."
    assert (notes.agent, notes.team) == (["tests live in tests/"], ["use tabs"])


def test_question_must_start_a_line():
    assert extract_question("  QUESTION: which file?") == "which file?"
    assert extract_question("I looked around.\n\nQUESTION: which file?\nThe old one?") == (
        "which file?\nThe old one?"
    )
    assert extract_question("Done. QUESTION: none") is None


def test_verdicts():
    assert parse_verdict("APPROVE: tidy work").feedback == "tidy work"
    assert parse_verdict("APPROVE").approved
    rejected = parse_verdict("I read the diff.\n\nCHANGES:\n- add tests")
    assert (rejected.approved, rejected.feedback) == (False, "- add tests")
    with pytest.raises(ProtocolError):
        parse_verdict("Looks fine to me")


def test_replies():
    assert parse_reply("ANSWER: English").text == "English"
    assert parse_reply("ESCALATE: the brief is silent on this") == Reply(
        "escalate", "the brief is silent on this"
    )
    assert parse_reply("I cannot tell.\nESCALATE") == Reply("escalate", "")
    with pytest.raises(ProtocolError):
        parse_reply("I think English")


def test_json_plans_tolerate_prose_and_code_fences():
    task = '{"title": "T", "description": "D", "assignee": "Ada"}'
    text = f'Here you go:\n```json\n{{"tasks": [{task}]}}\n```'
    assert parse_json(text, LeadPlan).tasks[0].assignee == "Ada"
    assert parse_json('{"question": "Which repo?"}', CaptainPlan).question == "Which repo?"


@pytest.mark.parametrize("text", ["no json here", '{"tasks": [{"title": "T"}]}', "{not json}"])
def test_bad_json_plans_are_rejected(text):
    with pytest.raises(ProtocolError):
        parse_json(text, LeadPlan)


def test_memory_appends_dated_notes_per_agent_and_team(tmp_path):
    memory = MemoryStore(tmp_path)
    assert memory.agent_notes("Ada") == ""
    memory.remember_for_agent("Ada", ["likes small PRs", ""])
    memory.remember_for_agent("Ada", ["tests live in tests/"])
    memory.remember_for_team("Alpha Team", ["use tabs"])
    lines = memory.agent_notes("Ada").splitlines()
    assert [line.split(": ", 1)[1] for line in lines] == ["likes small PRs", "tests live in tests/"]
    assert "use tabs" in memory.team_notes("Alpha Team")
    assert (tmp_path / "teams" / "alpha-team" / "notes.md").exists()


def test_memory_archives_everything_before_trimming(tmp_path):
    memory = MemoryStore(tmp_path, max_chars=300)
    for index in range(12):
        memory.remember_for_agent("Ada", [f"fact number {index} " + "x" * 20])

    notes = memory.agent_notes("Ada")
    assert len(notes) <= 300
    assert "fact number 11" in notes and "fact number 0 " not in notes
    assert notes.startswith("(Older notes archived")

    archives = sorted((tmp_path / "agents" / "ada" / "archive").glob("*.md"))
    assert archives, "nothing was archived"
    everything = "".join(path.read_text() for path in archives) + notes
    assert all(f"fact number {index} " in everything for index in range(12))


def test_every_agent_is_told_how_the_workplace_runs():
    """Without this, Leads ask for git commands and workers wait for a shell they never get."""
    role = Role(name="Engineer", purpose="Build.", instructions="Carefully.", model="m")
    prompt = build_system_prompt(
        Agent(name="Ada", role_id=1, team_id=1), role, agent_notes="", team_notes=""
    )
    assert "Nobody has a shell or git" in prompt
    assert "opens one pull request" in prompt
    assert prompt.startswith("You are Ada, a Engineer.")


def test_agents_are_told_their_tools_and_not_to_invent_findings():
    """Seen live: a Captain with no tools reported commits and command output it never saw."""

    def prompt_for(tools: list[str]) -> str:
        role = Role(name="R", purpose="P.", instructions="I.", model="m", allowed_tools=tools)
        return build_system_prompt(Agent(name="A", role_id=1), role, agent_notes="", team_notes="")

    assert "You have no tools." in prompt_for([])
    assert "Your only tools are: Read, Grep." in prompt_for(["Read", "Grep"])
    assert "Never describe a check, command, file, commit or result" in prompt_for([])


def test_markers_wrapped_in_markdown_are_recognised():
    """Seen live: QA replied '**APPROVE**' and the task was blocked for a format error."""
    approved = parse_verdict("**APPROVE**\n\nThe diff changes only `README.md`.")
    assert (approved.approved, approved.feedback) == (True, "The diff changes only `README.md`.")
    assert parse_verdict("## CHANGES:\n- add tests").feedback == "- add tests"
    assert parse_verdict("**APPROVE:** tidy").feedback == "tidy"
    assert parse_verdict("APPROVED. Tidy work").feedback == "Tidy work"
    assert parse_reply("ESCALATED: the brief is silent").text == "the brief is silent"
    assert parse_reply("**ANSWER:** English").text == "English"
    assert parse_reply("`ESCALATE`") == Reply("escalate", "")
    assert extract_question("**QUESTION:** which file?") == "which file?"
    body, notes = split_notes("Done.\n- **NOTE:** tests live in tests/\n**TEAM NOTE:** use tabs")
    assert (body, notes.agent, notes.team) == ("Done.", ["tests live in tests/"], ["use tabs"])
