"""Protected files: only a Configurator may change them, and nobody may write secrets."""

from pathlib import Path

import pytest
from sqlmodel import Session, select

from tests.conftest import _role, fresh_seed, writes
from tests.test_flows import add_ready_task
from workforce import staffing
from workforce.agents.policy import check_tool_call, in_scope, out_of_scope
from workforce.models import Agent, Incident, Project, Role, Team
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


# --- files only the owner changes -----------------------------------------------------

OWNER_ONLY = ["src/guard.py", "deploy/*"]


@pytest.fixture
def locked(guarded):
    """On top of the protected files, Demo has files that no agent may change at all."""
    with Session(guarded.engine) as session:
        project = session.exec(select(Project)).one()
        project.owner_only = OWNER_ONLY
        session.add(project)
        session.commit()
    return guarded


def test_not_even_the_configurator_can_change_a_file_only_the_owner_changes(locked, ids):
    locked.runner.script("Bo", writes("deploy/compose.yml"))
    task = add_ready_task(locked, ids.alpha, ids.bo)
    locked.drain()

    assert locked.task(task).status is S.BLOCKED
    request = locked.runner.requests_for("Bo")[0]
    assert request.protected == tuple(OWNER_ONLY) and request.owner_only == tuple(OWNER_ONLY)
    assert (
        "Only the owner changes these files; no agent may, whatever its role: "
        "src/guard.py, deploy/*" in request.system_prompt
    )
    assert "You are the only one who may change this project's protected files: package.json" in (
        request.system_prompt
    )


def test_an_engineer_is_told_which_files_are_the_configurators_and_which_the_owners(locked, ids):
    locked.runner.script("Ada", writes("src/guard.py"))
    task = add_ready_task(locked, ids.alpha, ids.ada)
    locked.drain()

    assert locked.task(task).status is S.BLOCKED
    request = locked.runner.requests_for("Ada")[0]
    assert request.protected == (*PROTECTED, *OWNER_ONLY)
    assert "Protected files: package.json, vite.config.*, .github/*. You cannot" in (
        request.system_prompt
    )
    assert "no agent may, whatever its role: src/guard.py, deploy/*" in request.system_prompt


def test_the_guard_says_only_the_owner_may_when_refusing():
    refused = check_tool_call(
        "Edit", {"file_path": "deploy/compose.yml"}, worktree=Path("/w"), write_scope=["*"],
        owner_only=OWNER_ONLY,
    )  # fmt: skip
    assert refused == "deploy/compose.yml may be changed only by the owner. No agent may write it."
    reading = check_tool_call(
        "Read", {"file_path": "deploy/compose.yml"}, worktree=Path("/w"), write_scope=[],
        owner_only=OWNER_ONLY,
    )  # fmt: skip
    assert reading is None, "anyone may read them"


def test_an_older_database_gains_the_owner_only_list_empty(tmp_path):
    from sqlalchemy import text

    from workforce.db import init_db, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    init_db(engine)
    with engine.begin() as connection:  # as it was one version ago
        connection.execute(text("ALTER TABLE project DROP COLUMN owner_only"))
        for table in ("team", "agent", "directive"):  # added in later versions
            connection.execute(text(f"ALTER TABLE {table} DROP COLUMN person_id"))
        connection.execute(text("DROP TABLE person"))
        connection.execute(text("ALTER TABLE chatmessage DROP COLUMN person_id"))
        connection.execute(text("DROP INDEX ix_transcript_charged_to"))
        connection.execute(text("ALTER TABLE transcript DROP COLUMN charged_to"))
        connection.execute(text("ALTER TABLE team DROP COLUMN flow"))
        connection.execute(text("ALTER TABLE team DROP COLUMN intake"))
        connection.execute(text("ALTER TABLE team DROP COLUMN asking"))
        connection.execute(text("ALTER TABLE team DROP COLUMN handoffs"))
        connection.execute(text("ALTER TABLE brief DROP COLUMN notes"))
        connection.execute(text("ALTER TABLE brief DROP COLUMN feedback"))
        connection.execute(text("ALTER TABLE brief DROP COLUMN plan_round"))
        connection.execute(text("ALTER TABLE task DROP COLUMN step_of"))
        connection.execute(text("ALTER TABLE task DROP COLUMN step"))
        connection.execute(text("ALTER TABLE task DROP COLUMN steps_done"))
        for column in ("step_target", "path", "steps_running"):
            connection.execute(text(f"ALTER TABLE task DROP COLUMN {column}"))
        connection.execute(text("ALTER TABLE notification DROP COLUMN person_id"))
        connection.execute(text("ALTER TABLE task DROP COLUMN asked_up"))
        columns = "name, repo_owner, repo_name, default_branch, checks, setup_command, deps"
        row = "'Old', 'o', 'r', 'main', '{}', '', '[]', '[]'"
        connection.execute(text(f"INSERT INTO project ({columns}, protected) VALUES ({row})"))
        connection.execute(text("PRAGMA user_version = 26"))
    init_db(engine)
    with Session(engine) as session:
        assert session.exec(select(Project)).one().owner_only == []


def test_a_team_made_bigger_in_the_office_survives_a_re_seed(engine, ids, tmp_path):
    """The size is saved apart from the team; the seed used to check before applying it."""
    overlay = staffing.Overlay(tmp_path / "office.toml")
    with Session(engine) as session:
        [team] = staffing.copy_team(session, overlay, template_id=ids.alpha, count=1,
                                    project_id=ids.project, name="Grown")  # fmt: skip
        staffing.set_team_size(session, overlay, team.id, 6)
        role = session.exec(select(Role).where(Role.name == "Engineer")).one()
        for _ in range(6 - len(session.exec(select(Agent).where(Agent.team_id == team.id)).all())):
            staffing.add_member(session, overlay, team_id=team.id, name="", role_id=role.id)
        session.commit()
        seed(session, fresh_seed())
        staffing.apply_overlay(session, overlay)
        session.commit()
        grown = session.get_one(Team, team.id)
        assert grown.max_agents == 6
        assert len(session.exec(select(Agent).where(Agent.team_id == team.id)).all()) == 6
