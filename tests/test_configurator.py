"""Protected files: only a Configurator may change them, and nobody may write secrets."""

from pathlib import Path

import pytest
from sqlmodel import Session, select

from tests.conftest import _role, fresh_seed, writes
from tests.test_flows import add_ready_task
from workforce.agents.policy import check_tool_call, in_scope, out_of_scope
from workforce.models import Incident
from workforce.models import TaskStatus as S
from workforce.seed import seed

PROTECTED = ["package.json", "vite.config.*", ".github/*"]


@pytest.fixture
def guarded(harness):
    """Demo protects its config files; Bo becomes the team's Configurator."""
    data = fresh_seed()
    data["projects"][0]["protected"] = PROTECTED
    for role in data["roles"]:
        if role["name"] == "Engineer":
            role["write_scope"] = ["*"]  # as wide as it gets, to show protection still holds
    data["roles"].append(
        _role("Configurator", allowed_tools=["Read", "Edit", "Write"], write_scope=PROTECTED)
        | {"config_editor": True}
    )
    next(agent for agent in data["agents"] if agent["name"] == "Bo")["role"] = "Configurator"
    with Session(harness.engine) as session:
        seed(session, data)
        session.commit()
    return harness


def finish(harness) -> None:
    harness.runner.script("Quinn", "APPROVE: fine")
    harness.runner.script("Lena", "APPROVE")
    harness.drain()


def test_an_engineer_with_the_widest_scope_still_cannot_change_a_protected_file(guarded, ids):
    guarded.runner.script("Ada", writes("package.json"))
    task = add_ready_task(guarded, ids.alpha, ids.ada)
    guarded.drain()
    assert guarded.task(task).status is S.BLOCKED
    reason = guarded.task(task).blocked_reason
    assert reason == "Changes to protected files were discarded: package.json"
    request = guarded.runner.requests_for("Ada")[0]
    assert request.protected == tuple(PROTECTED)
    assert "Protected files: package.json, vite.config.*, .github/*. You cannot change" in (
        request.system_prompt
    )
    with Session(guarded.engine) as session:  # and it counts as a failure to learn from
        assert [i.kind for i in session.exec(select(Incident))] == ["scope"]


def test_the_configurator_can_and_its_change_still_goes_through_review(guarded, ids):
    guarded.runner.script("Bo", writes("package.json"))
    task = add_ready_task(guarded, ids.alpha, ids.bo)
    finish(guarded)
    assert guarded.task(task).status is S.AWAITING_SIGNOFF  # the owner still signs off
    request = guarded.runner.requests_for("Bo")[0]
    assert request.protected == ()
    assert "You are the only one who may change this project's protected files" in (
        request.system_prompt
    )


def test_the_configurator_is_held_to_its_own_scope(guarded, ids):
    guarded.runner.script("Bo", writes("src/app.py"))
    task = add_ready_task(guarded, ids.alpha, ids.bo)
    guarded.drain()
    assert guarded.task(task).status is S.BLOCKED


def test_a_lead_is_told_who_may_change_protected_files(guarded, ids):
    from workforce.owner import OwnerDesk

    with Session(guarded.engine) as session:
        OwnerDesk(session).brief_team(ids.alpha, "Add a dependency")
        session.commit()
    guarded.runner.script("Lena", "QUESTION: which one?")
    guarded.dispatcher.tick()
    guarded.dispatcher.wait_idle()
    lead = guarded.runner.requests_for("Lena")[0]
    roster = next(line for line in lead.prompt.splitlines() if line.startswith("- Configurator"))
    assert "May change: " in roster and "The only one who may change protected" in roster
    assert "Planners: give such changes to the team's Configurator" in lead.system_prompt


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("src/app.ts", True),
        ("package.json", False),
        ("packages/ui/package.json", False),  # the same file deeper down
        ("vite.config.ts", False),
        (".github/workflows/ci.yml", False),
        ("docs/package.json.md", True),
    ],
)
def test_protected_patterns(path, allowed):
    assert in_scope(path, ["*"], PROTECTED) is allowed
    assert in_scope(path, ["*"]) is True  # for a role that may edit them


@pytest.mark.parametrize("path", [".env", "server/.env.local", "keys/app.pem", "id.key"])
def test_nobody_may_write_a_secrets_file(path):
    assert not in_scope(path, ["*"])
    assert out_of_scope([path, "a.txt"], ["*"]) == [path]
    refused = check_tool_call("Write", {"file_path": path}, worktree=Path("/w"), write_scope=["*"])
    assert refused == f"{path} may hold secrets. No agent may write it."
    assert check_tool_call("Read", {"file_path": path}, worktree=Path("/w"), write_scope=[]) is None
    assert in_scope(".env.example", ["*"])


def test_the_guard_names_the_configurator_when_refusing():
    refused = check_tool_call(
        "Edit", {"file_path": "package.json"}, worktree=Path("/w"), write_scope=["*"],
        protected=PROTECTED,
    )  # fmt: skip
    assert refused == "package.json is a protected file. Only a Configurator may change it."
