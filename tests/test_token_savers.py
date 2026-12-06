"""Places where code settles something an agent used to be asked."""

from dataclasses import replace
from pathlib import Path

import pytest
from sqlmodel import Session, select

from tests.conftest import SAFE_FACTS, _role, fresh_seed, writes
from workforce.board.service import Board
from workforce.chat.commands import OwnerCommands
from workforce.github.client import GitHubClient
from workforce.models import Brief, Directive, PackageRequest, PackageStatus, Role
from workforce.models import TaskStatus as S
from workforce.packages import service as packages
from workforce.sandbox.client import Checks
from workforce.sandbox.server import RunResult
from workforce.seed import seed

PACKAGE = "PACKAGE: zod@3.23.8: The form needs schema validation and nothing here does it."


class FakeSandbox:
    """Answers each of the project's checks as the test says, and notes what it saw."""

    def __init__(self) -> None:
        self.failing: dict[str, str] = {}
        self.ran: list[tuple[str, bool]] = []

    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult:
        self.ran.append((command, (cwd / "src" / "a.py").is_file()))
        if command in self.failing:
            return RunResult(exit_code=1, output=self.failing[command])
        return RunResult(exit_code=0, output="ok")


@pytest.fixture
def checked(harness, tmp_path):
    """Demo has a build and a test, and the system can run them."""
    data = fresh_seed()
    data["projects"][0] |= {
        "checks": {"build": "npm run build", "test": "npm test", "python": "python {args}"},
        "protected": ["src/settings.py"],
    }
    with Session(harness.engine) as session:
        seed(session, data)
        session.commit()
    sandbox = FakeSandbox()
    harness.staff.deps = replace(harness.staff.deps, deps_dir=tmp_path / "deps", sandbox=sandbox)
    harness.sandbox = sandbox
    return harness


def say(harness, text: str) -> str:
    with Session(harness.engine) as session:
        reply = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle(text)
        session.commit()
        return reply


def events(harness, task_id: int, kind: str) -> list[tuple[str, str]]:
    with Session(harness.engine) as session:
        found = Board(session).events(task_id)
        return [(event.actor, event.detail) for event in found if event.kind == kind]


# --- 1. checks run before QA ----------------------------------------------------------


def test_work_that_fails_a_check_goes_straight_back_without_costing_a_review(checked):
    checked.sandbox.failing = {"npm test": "FAIL src/a.test.js\n1 failed"}
    checked.runner.script("Ada", writes("src/a.py"))
    say(checked, "/task Ada: Add the thing")
    checked.drain()  # sent back to Ada, who has no second reply scripted yet

    assert checked.runner.requests_for("Quinn") == [], "QA was never asked"
    assert checked.sandbox.ran == [("npm run build", True), ("npm test", True)]
    assert checked.task(1).review_rounds == 1
    ((who, feedback),) = events(checked, 1, "feedback")
    assert who == "The checks"
    assert "The project's check 'test' failed (exit code 1)" in feedback
    assert "1 failed" in feedback and "not sent for review" in feedback

    # The author is told exactly what failed and fixes it.
    checked.sandbox.failing = {}
    checked.runner.script("Ada", writes("src/a.py", "Fixed the test.", "fixed\n"))
    checked.runner.script("Quinn", "APPROVE: does what was asked")
    say(checked, "/retry 1")
    checked.drain()
    assert "The project's check 'test' failed" in checked.runner.requests_for("Ada")[1].prompt
    assert checked.task(1).status is S.AWAITING_SIGNOFF


def test_qa_is_told_the_checks_passed_and_does_not_repeat_them(checked):
    checked.runner.script("Ada", writes("src/a.py"))
    checked.runner.script("Quinn", "APPROVE: does what was asked")
    say(checked, "/task Ada: Add the thing")
    checked.drain()
    asked = checked.runner.requests_for("Quinn")[0].prompt
    assert "already run the project's checks on this branch: every check passed: build, test." in (
        asked
    )
    assert "Do not run them again" in asked
    assert "python" not in [command for command, _ in checked.sandbox.ran], "not a check"


# --- 2. the Lead's approval, when it would add nothing --------------------------------


def test_fully_checked_routine_work_reaches_the_owner_without_the_lead(checked):
    checked.runner.script("Ada", writes("src/a.py"))
    checked.runner.script("Quinn", "APPROVE: does what was asked")
    say(checked, "/task Ada: Add the thing")
    checked.drain()

    assert checked.task(1).status is S.AWAITING_SIGNOFF
    assert checked.runner.requests_for("Lena") == [], "the Lead was never asked"
    assert events(checked, 1, "approval") == [
        (
            "The checks",
            "Approved without the Lead: QA approved it, every check passed and no protected "
            "file was changed.",
        )
    ]
    assert len(checked.pulls) == 1


def test_a_change_to_a_protected_file_still_needs_the_lead(checked):
    with Session(checked.engine) as session:
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        engineer.config_editor = True  # so the change is allowed at all
        session.add(engineer)
        session.commit()
    checked.runner.script("Ada", writes("src/settings.py"))
    checked.runner.script("Quinn", "APPROVE: does what was asked")
    checked.runner.script("Lena", "APPROVE")
    say(checked, "/task Ada: Change the setting")
    checked.drain()
    assert len(checked.runner.requests_for("Lena")) == 1
    assert events(checked, 1, "approval")[0][0] == "Lena (Lead)"
    assert checked.task(1).status is S.AWAITING_SIGNOFF


def test_without_checks_to_vouch_for_the_work_the_lead_still_approves(harness):
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE: does what was asked")
    harness.runner.script("Lena", "APPROVE")
    say(harness, "/task Ada: Add the thing")
    harness.drain()
    assert len(harness.runner.requests_for("Lena")) == 1
    assert harness.task(1).status is S.AWAITING_SIGNOFF


def test_qa_asking_for_changes_is_never_overridden(checked):
    checked.runner.script("Ada", writes("src/a.py"), writes("src/a.py", "Handled it.", "x\n"))
    checked.runner.script("Quinn", "CHANGES: it ignores empty input", "APPROVE: now it does")
    say(checked, "/task Ada: Add the thing")
    checked.drain()
    assert events(checked, 1, "feedback")[0] == ("Quinn (QA)", "it ignores empty input")
    assert checked.task(1).status is S.AWAITING_SIGNOFF and checked.task(1).review_rounds == 1


# --- 3. a request that names its team -------------------------------------------------


def test_a_message_that_names_its_team_goes_straight_to_that_lead(harness):
    assert say(harness, "alpha: Add a dark mode") == "Brief 1 sent to the Lead of Alpha."
    with Session(harness.engine) as session:
        assert session.exec(select(Directive)).all() == [], "the Captain plans nothing"
        assert session.exec(select(Brief)).one().text == "Add a dark mode"
    # Anything else still goes to the Captain, who also spots rules and withdrawals.
    assert say(harness, "Note: add a dark mode").startswith("Sent to the Captain as request 1.")
    assert say(harness, "Add a dark mode").startswith("Sent to the Captain as request 2.")


# --- 5. a package with nothing against it ---------------------------------------------


def test_only_facts_that_are_complete_and_free_of_warnings_count_as_clean():
    assert packages.is_clean(SAFE_FACTS)
    assert not packages.is_clean(f"{SAFE_FACTS}\n- WARNING: it runs code when installed.")
    assert not packages.is_clean(f"{SAFE_FACTS}\n- Weekly downloads could not be checked.")
    assert not packages.is_clean("- Downloads last week: 5,000,000.")  # nothing on safety
    assert not packages.is_clean("")


def test_a_package_with_nothing_against_it_is_approved_by_code(harness):
    data = fresh_seed()
    data["projects"][0] |= {"protected": ["package*.json"]}
    data["roles"].append(
        _role("Configurator", allowed_tools=["Read"], write_scope=["package*.json"])
        | {"config_editor": True}
    )
    next(agent for agent in data["agents"] if agent["name"] == "Bo")["role"] = "Configurator"
    with Session(harness.engine) as session:
        seed(session, data)
        session.commit()
    harness.facts["zod"] = SAFE_FACTS
    harness.runner.script("Ada", PACKAGE)
    say(harness, "/task Ada: Validate the form")
    harness.drain()  # as far as the Configurator being given the job

    with Session(harness.engine) as session:
        asked = session.exec(select(PackageRequest)).one()
    assert (asked.status, asked.decided_by) == (PackageStatus.APPROVED, "The system")
    assert "no warnings" in asked.note
    assert harness.runner.requests_for("Lena") == [], "nobody was asked to decide"
    assert harness.task(2).title == "Add package zod@3.23.8", "the Configurator adds it as usual"


def test_a_clean_package_nobody_can_add_is_still_a_question_for_the_lead(harness):
    harness.facts["zod"] = SAFE_FACTS  # but this team has no Configurator
    harness.runner.script("Ada", PACKAGE, writes("src/a.py", "Did it without the package."))
    harness.runner.script("Lena", "REJECT: use the built-in checks instead", "APPROVE")
    harness.runner.script("Quinn", "APPROVE: fine")
    say(harness, "/task Ada: Validate the form")
    harness.drain()
    with Session(harness.engine) as session:
        asked = session.exec(select(PackageRequest)).one()
    assert (asked.status, asked.decided_by) == (PackageStatus.REJECTED, "Lena (Lead)")
