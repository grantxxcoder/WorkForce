"""The Archivist's daily sweep: code finds the work, checks it, builds and reports."""

import json
import shutil
import tomllib
from datetime import UTC, datetime, time
from pathlib import Path

import pytest
from sqlmodel import Session, select

from tests.conftest import git
from tests.test_office import ARCHIVIST_SEED
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.models import Notification
from workforce.seed import seed
from workforce.workflows.binder import Binder

pytest.importorskip("weasyprint")
REPO = Path(__file__).parents[1]
EXAMPLE = (REPO / "manual" / "sections" / "02-roles.toml").read_text()
COVERS = tomllib.loads(EXAMPLE)["covers"]
PLAN = """sections = [
  { number = 2, title = "Roles & Limits", group = "People & permissions" },
  { number = 3, title = "Talking to WorkForce", group = "How it works" },
]
"""


def commit(source: Path, message: str) -> str:
    git(source, "add", "-A")
    git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return git(source, "rev-parse", "HEAD").strip()


@pytest.fixture
def binder_repo(remote: Path, tmp_path: Path) -> Path:
    """The demo repository with a binder: the Roles section current, section 3 missing."""
    source = tmp_path / "binder-source"
    git(tmp_path, "clone", "-q", str(remote), str(source))
    for folder in ("figures", "badgers"):
        shutil.copytree(REPO / "manual" / folder, source / "manual" / folder)
    (source / "manual" / "sections").mkdir()
    shutil.copy(REPO / "manual" / "RULES.md", source / "manual" / "RULES.md")
    (source / "manual" / "plan.toml").write_text(PLAN)
    for path in COVERS:
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        (source / path).write_text("v1\n")
    first = commit(source, "the code")
    roles = _with(EXAMPLE, reviewed_at=first).replace('badger = "01"\n', "")
    (source / "manual" / "sections" / "02-roles.toml").write_text(roles)
    commit(source, "the binder")
    git(source, "push", "-q", "origin", "main")
    return source


def _with(text: str, **fields: str) -> str:
    lines = []
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip()
        lines.append(f'{key} = "{fields[key]}"' if key in fields and "=" in line else line)
    return "\n".join(lines) + "\n"


def section_three(colour: str = "olive") -> str:
    text = EXAMPLE.replace("number = 2", "number = 3").replace('badger = "01"\n', "")
    return text.replace('colour = "sage"', f'colour = "{colour}"').replace(
        'title = "Roles & Limits"', 'title = "Talking to WorkForce"'
    )


def writes_section(text: str, summary: str = "Wrote it.", path: str = "") -> object:
    def act(request: AgentRequest) -> AgentOutcome:
        target = request.worktree / (path or "manual/sections/03-talking-to-workforce.toml")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        reply = {"status": "done", "summary": summary, "question": "", "notes": [],
                 "team_notes": []}  # fmt: skip
        return AgentOutcome(ok=True, summary=json.dumps(reply), structured=reply)

    return act


def unsure(question: str) -> object:
    def act(request: AgentRequest) -> AgentOutcome:
        reply = {"status": "unsure", "summary": "", "question": question, "notes": [],
                 "team_notes": []}  # fmt: skip
        return AgentOutcome(ok=True, summary=json.dumps(reply), structured=reply)

    return act


@pytest.fixture
def sweep(harness, binder_repo, tmp_path):
    with Session(harness.engine) as session:
        seed(session, json.loads(json.dumps(ARCHIVIST_SEED)))
        session.commit()
    now = {"at": datetime(2026, 12, 7, 16, 30, tzinfo=UTC)}
    harness.dispatcher._workflows.append(
        Binder(
            harness.engine,
            harness.staff,
            at=time(17, 0),
            timezone="Europe/London",
            out_dir=tmp_path / "binder",
            clock=lambda: now["at"],
        )
    )

    def at(hour: int, minute: int = 0) -> list[Notification]:
        now["at"] = datetime(2026, 12, 7, hour, minute, tzinfo=UTC)
        harness.drain()
        with Session(harness.engine) as session:
            query = select(Notification).where(Notification.dedupe_key.startswith("binder:"))
            return list(session.exec(query))

    return at


def merged_file(harness, path: str) -> str:
    branch = next(b for b in harness.remote_branches() if "binder" in b)
    return git(harness.remote, "show", f"{branch}:{path}")


def test_at_five_the_archivist_writes_what_is_missing_and_code_does_the_rest(
    harness, sweep, binder_repo
):
    harness.runner.script("Dewey", writes_section(section_three(), "Wrote the chat section."))
    assert sweep(16, 59) == []  # not yet

    [note] = sweep(17, 5)

    assert "1 sections written" in note.text and "for you to merge" in note.text
    assert note.attachment.endswith("WorkForce Binder.pdf")
    assert Path(note.attachment).read_bytes().startswith(b"%PDF")
    written = tomllib.loads(merged_file(harness, "manual/sections/03-talking-to-workforce.toml"))
    head = git(binder_repo, "rev-parse", "HEAD").strip()
    assert (written["reviewed_at"], str(written["reviewed"])) == (head, "2026-12-07")
    assert written["badger"]  # given by code
    branch = next(b for b in harness.remote_branches() if "binder" in b)
    files = git(harness.remote, "ls-tree", "-r", "--name-only", branch)
    assert "manual/WorkForce Binder.pdf" in files
    [pull] = harness.pulls
    assert pull["title"] == "Binder: 1 sections brought up to date"
    [request] = harness.runner.requests_for("Dewey")
    assert request.write_scope == ["manual/sections/*"]
    assert "Run" not in request.allowed_tools
    assert "<rules>" in request.prompt and "Talking to WorkForce" in request.prompt
    assert sweep(17, 30) == [note]  # once a day


def test_a_section_that_breaks_a_rule_gets_one_chance_to_be_fixed(harness, sweep):
    harness.runner.script(
        "Dewey", writes_section(section_three("pink")), writes_section(section_three())
    )
    [note] = sweep(17, 5)

    first, second = harness.runner.requests_for("Dewey")
    assert "was refused for breaking" not in first.prompt
    assert "Colour 'pink' is not one of" in second.prompt
    assert "1 sections written" in note.text


def test_twice_refused_or_written_outside_the_sections_is_set_aside(harness, sweep):
    harness.runner.script(
        "Dewey", writes_section(section_three(), path="manual/RULES.md"),
        writes_section(section_three(), path="manual/RULES.md"),
    )  # fmt: skip
    [note] = sweep(17, 5)

    assert "0 sections written" in note.text and "1 set aside" in note.text
    assert "Only section files may change" in note.text
    assert harness.pulls == []


def test_an_unsure_archivist_leaves_the_section_and_the_question_reaches_the_owner(harness, sweep):
    harness.runner.script("Dewey", unsure("Is the /binder command built or planned?"))
    [note] = sweep(17, 5)

    assert "questions for you: 03 Talking to WorkForce: Is the /binder command" in note.text
    assert harness.pulls == []


def test_a_section_whose_code_changed_is_revisited_with_the_changes(harness, sweep, binder_repo):
    (binder_repo / "manual" / "plan.toml").write_text(PLAN.split("\n  { number = 3")[0] + "\n]\n")
    (binder_repo / COVERS[2]).write_text("v2: routes by load\n")
    commit(binder_repo, "Route by load")
    git(binder_repo, "push", "-q", "origin", "main")
    harness.runner.script(
        "Dewey", writes_section(EXAMPLE.replace('badger = "01"\n', ""),
                                path="manual/sections/02-roles.toml"),
    )  # fmt: skip
    [note] = sweep(17, 5)

    [request] = harness.runner.requests_for("Dewey")
    assert "Revisit binder section 02" in request.prompt
    assert "Route by load" in request.prompt and "v2: routes by load" in request.prompt
    assert "1 sections written" in note.text


def test_nothing_to_do_means_no_run_and_a_short_note(harness, sweep, binder_repo):
    (binder_repo / "manual" / "plan.toml").write_text(PLAN.split("\n  { number = 3")[0] + "\n]\n")
    commit(binder_repo, "only one section planned")
    git(binder_repo, "push", "-q", "origin", "main")

    [note] = sweep(17, 5)

    assert "all 1 sections match the code" in note.text
    assert harness.runner.calls == [] and harness.pulls == []


def test_no_new_sweep_while_the_last_ones_pull_request_waits(harness, sweep):
    from workforce.workflows.binder import ask_for_one_now

    harness.runner.script("Dewey", writes_section(section_three()))
    sweep(17, 5)
    with Session(harness.engine) as session:
        ask_for_one_now(session)
        session.commit()

    notes = sweep(17, 40)

    assert "still waiting for you" in notes[-1].text
    assert len(harness.pulls) == 1 and len(harness.runner.calls) == 1

    harness.pulls[0]["closed"] = True  # merged
    with Session(harness.engine) as session:
        ask_for_one_now(session)
        session.commit()
    harness.runner.script("Dewey", writes_section(section_three()))  # main never got it
    assert "1 sections written" in sweep(17, 50)[-1].text


def test_with_the_daily_sweep_off_the_archivist_sweeps_only_when_asked(harness, sweep):
    from workforce.workflows.binder import ask_for_one_now

    harness.dispatcher._workflows[-1]._daily = False
    assert sweep(17, 5) == [] and harness.runner.calls == [], "no run and no message"

    with Session(harness.engine) as session:
        ask_for_one_now(session)
        session.commit()
    harness.runner.script("Dewey", writes_section(section_three()))
    assert "1 sections written" in sweep(17, 10)[-1].text


def test_the_daily_sweep_is_off_unless_turned_on():
    from workforce.config import Settings

    assert Settings().binder_daily is False
