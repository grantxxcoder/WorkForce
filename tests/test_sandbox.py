"""Agents can run a project's own checks, by name, sealed off from everything else."""

import asyncio
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import fresh_seed, writes
from tests.test_flows import add_ready_task
from workforce.agents.policy import RUN_TOOL_CALL, check_tool_call, unsupported_tools
from workforce.agents.prompts import build_system_prompt
from workforce.agents.protocol import WorkReport
from workforce.agents.runner import (
    AgentRequest,
    can_run_checks,
    describe_checks,
    run_check_handler,
)
from workforce.models import Agent, Project, Role
from workforce.sandbox.client import Checks, SandboxClient, SandboxError
from workforce.sandbox.server import MAX_OUTPUT_CHARS, RunResult, create_sandbox_app
from workforce.sandbox.setup import (
    STAMP,
    SetupError,
    deps_home,
    fingerprint,
    install,
    outdated,
    project_from_seed,
)
from workforce.seed import SeedError, seed

# The test client stands in for the network; it dislikes per-call timeouts, real HTTP does not.
pytestmark = pytest.mark.filterwarnings("ignore:You should not use the 'timeout' argument")


@pytest.fixture
def box(tmp_path):
    worktrees, deps = tmp_path / "worktrees", tmp_path / "deps"
    checkout = worktrees / "ada" / "task-1"
    checkout.mkdir(parents=True)
    (deps / "gym" / "node_modules").mkdir(parents=True)
    (deps / "gym" / "node_modules" / "lib.txt").write_text("installed")
    http = TestClient(create_sandbox_app(worktrees_dir=worktrees, deps_dir=deps))
    return SandboxClient(http, "http://sandbox"), checkout, deps


def test_a_check_runs_in_the_checkout_and_reports_exit_code_and_output(box):
    sandbox, checkout, _ = box
    (checkout / "greeting.txt").write_text("hello")
    passed = sandbox.run(checkout, "cat greeting.txt", Checks())
    assert (passed.exit_code, passed.output, passed.timed_out) == (0, "hello", False)
    failed = sandbox.run(checkout, "echo broken >&2; exit 3", Checks())
    assert (failed.exit_code, failed.output) == (3, "broken\n")


def test_the_command_sees_no_secrets_from_the_service(box, monkeypatch):
    sandbox, checkout, _ = box
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret")
    assert "secret" not in sandbox.run(checkout, "env", Checks()).output


def test_installed_dependencies_are_visible_only_during_the_run(box):
    sandbox, checkout, deps = box
    checks = Checks(links={"node_modules": str(deps / "gym" / "node_modules")})
    assert sandbox.run(checkout, "cat node_modules/lib.txt", checks).output == "installed"
    assert not (checkout / "node_modules").exists()  # so it never shows up as a change
    # Tools may write scratch files beside the packages; the installed copy is untouched.
    scratch = "mkdir node_modules/.vite-temp && echo x > node_modules/.vite-temp/t && echo ok"
    assert sandbox.run(checkout, scratch, checks).output == "ok\n"
    assert sorted(p.name for p in (deps / "gym" / "node_modules").iterdir()) == ["lib.txt"]
    assert not (checkout / "node_modules").exists()
    # Dependencies that were never installed are simply absent; the check says so itself.
    absent = Checks(links={"node_modules": str(deps / "other" / "node_modules")})
    assert sandbox.run(checkout, "ls node_modules", absent).exit_code != 0


def test_a_slow_check_is_stopped(box):
    sandbox, checkout, _ = box
    slow = sandbox.run(checkout, "echo started; sleep 30", Checks(timeout_seconds=1))
    assert (slow.exit_code, slow.timed_out) == (124, True)
    assert slow.output == "started\n\n[stopped after 1 seconds]"


def test_long_output_keeps_its_end(box):
    sandbox, checkout, _ = box
    result = sandbox.run(checkout, "seq 1 5000; echo THE END", Checks())
    assert result.output.startswith("[earlier output cut]") and result.output.endswith("THE END\n")
    assert len(result.output) < MAX_OUTPUT_CHARS + 50


@pytest.mark.parametrize("where", ["../..", "../../..", "/etc", "missing"])
def test_only_checkouts_can_be_run_in(box, where):
    sandbox, checkout, _ = box
    with pytest.raises(SandboxError, match="is not a checkout"):
        sandbox.run(checkout / where, "ls", Checks())


@pytest.mark.parametrize(
    "links", [{"node_modules": "/etc"}, {"../escape": "DEPS/gym"}, {"a/b": "DEPS/gym"}]
)
def test_links_cannot_point_or_land_outside(box, links):
    sandbox, checkout, deps = box
    links = {name: source.replace("DEPS", str(deps)) for name, source in links.items()}
    with pytest.raises(SandboxError, match="Refusing to link"):
        sandbox.run(checkout, "ls", Checks(links=links))


# ------------------------------------------------------------------ the Run tool
class FakeSandbox:
    def __init__(self, result: RunResult | Exception) -> None:
        self.result = result
        self.ran: list[tuple[Path, str]] = []

    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult:
        self.ran.append((cwd, command))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


CHECKS = Checks(commands={"lint": "npm run lint", "build": "npm run build"})


def call(sandbox: FakeSandbox, name: str) -> tuple[str, bool]:
    reply = asyncio.run(run_check_handler(Path("/w"), CHECKS, sandbox)({"name": name}))
    return reply["content"][0]["text"], reply["is_error"]


def test_the_agent_names_a_check_and_the_owners_command_runs():
    sandbox = FakeSandbox(RunResult(exit_code=0, output="no errors\n"))
    assert call(sandbox, "lint") == ("lint: PASSED\nno errors", False)
    assert sandbox.ran == [(Path("/w"), "npm run lint")]
    failing = FakeSandbox(RunResult(exit_code=2, output="src/a.ts(3,1): error"))
    assert call(failing, "build") == ("build: FAILED (exit code 2)\nsrc/a.ts(3,1): error", False)


def test_the_agent_cannot_run_anything_else():
    sandbox = FakeSandbox(RunResult(exit_code=0, output=""))
    text, is_error = call(sandbox, "rm -rf /")
    assert text == "There is no check called 'rm -rf /'. Available: build, lint." and is_error
    assert sandbox.ran == []
    down = FakeSandbox(SandboxError("The sandbox could not be reached: refused"))
    assert call(down, "lint") == (
        "The check could not be run: The sandbox could not be reached: refused",
        True,
    )


def request(tools: list[str], checks: Checks = CHECKS) -> AgentRequest:
    return AgentRequest(
        system_prompt="", prompt="", worktree=Path("/w"), allowed_tools=tools, write_scope=[],
        model="m", max_turns=1, budget_usd=1.0, reply_model=WorkReport, checks=checks,
    )  # fmt: skip


def test_running_needs_the_tool_some_checks_and_a_sandbox():
    sandbox = FakeSandbox(RunResult(exit_code=0, output=""))
    assert can_run_checks(request(["Read", "Run"]), sandbox)
    assert not can_run_checks(request(["Read"]), sandbox)
    assert not can_run_checks(request(["Read", "Run"], Checks()), sandbox)
    assert not can_run_checks(request(["Read", "Run"]), None)
    assert "Available: build, lint." in describe_checks(CHECKS)


def test_the_guard_lets_run_through_only_when_it_was_granted():
    scope = {"worktree": Path("/w"), "write_scope": []}
    assert check_tool_call(RUN_TOOL_CALL, {"name": "lint"}, **scope, can_run=True) is None
    refused = check_tool_call(RUN_TOOL_CALL, {"name": "lint"}, **scope)
    assert refused == f"The tool {RUN_TOOL_CALL} is not permitted for this role."
    assert check_tool_call("Bash", {"command": "ls"}, **scope, can_run=True) is not None
    assert unsupported_tools(["Read", "Run", "Bash"]) == ["Bash"]


def test_agents_are_told_what_they_can_run(engine):
    with Session(engine) as session:
        ada = session.exec(select(Agent).where(Agent.name == "Ada")).one()
        role = session.get_one(Role, ada.role_id)
    role.allowed_tools = [*role.allowed_tools, "Run"]

    def prompt(checks: dict[str, str]) -> str:
        return build_system_prompt(
            ada, role, agent_notes="", team_notes="", checks=Checks(commands=checks)
        )

    told = prompt({"build": "npm run build", "lint": "npm run lint", "python": "python {args}"})
    assert "Edit, Write. They work on files" in told  # Run is described separately
    assert "run_check, which runs one of the project's checks" in told
    assert "by name: build, lint." in told
    # Longer runs and experiments are asked for, not waited on.
    assert 'set status to "run"' in told and "- python: runs `python {args}`" in told
    assert "a run is stopped at twice its estimate" in told
    assert "run_check" not in prompt({}).split("How this workplace runs")[0]
    assert 'status to "run"' not in prompt({})


# ------------------------------------------------------------------ end to end
def test_a_project_with_checks_gives_them_to_roles_that_may_run(make_harness, ids, tmp_path):
    harness = make_harness()
    data = fresh_seed()
    data["projects"][0] |= {
        "checks": {"lint": "npm run lint"},
        "setup_command": "npm ci",
        "deps": ["node_modules"],
    }
    engineer = next(role for role in data["roles"] if role["name"] == "Engineer")
    engineer["allowed_tools"] = [*engineer["allowed_tools"], "Run"]
    with Session(harness.engine) as session:
        seed(session, data)
        session.commit()
    object.__setattr__(harness.staff.deps, "deps_dir", tmp_path / "deps")

    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE: fine")
    harness.runner.script("Lena", "APPROVE")
    add_ready_task(harness, ids.alpha, ids.ada)
    harness.drain()

    worker, reviewer = (
        harness.runner.requests_for("Ada")[0],
        harness.runner.requests_for("Quinn")[0],
    )
    assert worker.checks.commands == {"lint": "npm run lint"}
    assert worker.checks.links == {"node_modules": str(tmp_path / "deps" / "demo" / "node_modules")}
    assert "by name: lint" in worker.system_prompt
    assert not reviewer.checks and "by name: lint" not in reviewer.system_prompt


def test_without_a_sandbox_nobody_gets_checks(harness, ids):
    with Session(harness.engine) as session:
        project = session.exec(select(Project)).one()
        project.checks = {"lint": "x"}
        for role in session.exec(select(Role)):
            role.allowed_tools = [*role.allowed_tools, "Run"]
            session.add(role)
        session.add(project)
        session.commit()
    harness.runner.script("Ada", writes("src/a.py"))
    add_ready_task(harness, ids.alpha, ids.ada)
    harness.dispatcher.tick()
    harness.dispatcher.wait_idle()
    assert not harness.runner.requests_for("Ada")[0].checks


def test_a_role_may_be_granted_run_but_not_a_shell(engine):
    data = fresh_seed()
    data["roles"][0]["allowed_tools"] = ["Read", "Bash"]
    with Session(engine) as session, pytest.raises(SeedError, match="ungoverned tools"):
        seed(session, data)


# ------------------------------------------------------------------ installing dependencies
SEED_FILE = """
[[projects]]
name = "Gym Growth"
repo_owner = "o"
repo_name = "r"
setup_command = "cp package.json installed.json && mkdir node_modules"
deps = ["node_modules"]
[projects.checks]
lint = "npm run lint"
"""


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def cloned(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "package.json").write_text("{}")
    git(origin, "add", ".")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first")
    repos = tmp_path / "repos"
    (repos / "o").mkdir(parents=True)
    git(tmp_path, "clone", "-q", str(origin), str(repos / "o" / "r"))
    seed_file = tmp_path / "seed.toml"
    seed_file.write_text(SEED_FILE)
    return seed_file, repos, tmp_path / "deps"


def test_setup_installs_from_the_default_branch_into_the_projects_own_folder(cloned):
    seed_file, repos, deps = cloned
    project = project_from_seed(seed_file, "gym growth")
    home = install(project, repos_dir=repos, deps_dir=deps)
    assert home == deps_home(deps, "Gym Growth") == deps / "gym-growth"
    assert (home / "node_modules").is_dir() and (home / "installed.json").read_text() == "{}"
    (home / "stale.txt").write_text("old")
    install(project, repos_dir=repos, deps_dir=deps)  # running it again starts clean
    assert not (home / "stale.txt").exists()


def test_setup_explains_what_is_missing(cloned, tmp_path):
    seed_file, repos, deps = cloned
    project = project_from_seed(seed_file, "Gym Growth")
    with pytest.raises(SetupError, match=r"No project called 'Nope' .* \(found: Gym Growth\)"):
        project_from_seed(seed_file, "Nope")
    with pytest.raises(SetupError, match="There is no copy of r yet"):
        install(project, repos_dir=tmp_path / "empty", deps_dir=deps)
    for command, problem in [
        ("", "has no setup_command"),
        ("exit 7", "failed with exit code 7"),
        ("true", "did not create: node_modules"),
    ]:
        broken = type(project)(**{**project.__dict__, "setup_command": command})
        with pytest.raises(SetupError, match=problem):
            install(broken, repos_dir=repos, deps_dir=deps)


def test_installed_dependencies_know_what_they_were_made_from(cloned, tmp_path):
    """Seen live: a dependency arrived with an update, the sandbox kept the old set, and a
    task was sent back three times for a check that failed on a file it never touched."""
    seed_file, repos, deps = cloned
    project = project_from_seed(seed_file, "Gym Growth")
    clone, ref = repos / "o" / "r", "origin/main"

    home = install(project, repos_dir=repos, deps_dir=deps)
    assert (home / STAMP).read_text() == fingerprint(clone, ref) != ""
    assert not outdated(clone, ref, home)

    origin = tmp_path / "origin"
    (origin / "README.md").write_text("words")  # not a dependency file: nothing to redo
    git(origin, "add", ".")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "docs")
    git(clone, "fetch", "-q", "origin")
    assert not outdated(clone, ref, home)

    (origin / "package.json").write_text('{"dependencies": {"left-pad": "1.3.0"}}')
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "a new dependency")
    git(clone, "fetch", "-q", "origin")
    assert outdated(clone, ref, home)
    install(project, repos_dir=repos, deps_dir=deps)
    assert not outdated(clone, ref, home)

    (home / STAMP).unlink()  # installed before this was recorded: redone once
    assert outdated(clone, ref, home)
    assert not outdated(tmp_path / "no-such-clone", ref, home), "nothing to compare with"
