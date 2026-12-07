import json
import shutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from workforce.agents.protocol import (
    Answer,
    CaptainPlan,
    ChatReply,
    Coaching,
    DrillDesign,
    LeadPlan,
    MorningPoints,
    PackageDecision,
    StandardPlan,
    Verdict,
    WorkReport,
)
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.db import init_db, make_engine, session_scope
from workforce.dispatcher import Dispatcher
from workforce.github.auth import StaticTokenProvider
from workforce.github.client import GitHubClient
from workforce.memory import MemoryStore
from workforce.models import Task
from workforce.packages.installer import InstallerError, PackageSpec
from workforce.sandbox.server import RunResult
from workforce.seed import seed
from workforce.training.workflow import Training
from workforce.workflows.answering import Answering
from workforce.workflows.base import Deps, Staff
from workforce.workflows.briefing import Briefing
from workforce.workflows.execution import Execution
from workforce.workflows.integration import Integration
from workforce.workflows.packages import Packages
from workforce.workflows.planning import Planning
from workforce.workflows.review import Review
from workforce.workspace.git import GitWorkspace

PR_URL = "https://github.test/acme/demo/pull/7"
READ_ONLY = ["Read", "Glob", "Grep"]


def _role(name: str, **extra: object) -> dict[str, object]:
    return {"name": name, "purpose": f"Be the {name}.", "instructions": "Be careful.",
            "model": "test-model", **extra}  # fmt: skip


SEED = {
    "projects": [{"name": "Demo", "repo_owner": "acme", "repo_name": "demo"}],
    "teams": [
        {"name": "Alpha", "type": "code", "project": "Demo"},
        {"name": "Beta", "type": "research", "project": "Demo"},
    ],
    "roles": [
        _role(
            "Engineer", allowed_tools=["Read", "Edit", "Write"], write_scope=["src/*", "README.md"]
        ),
        _role("Captain"),
        _role("Lead", allowed_tools=READ_ONLY),
        _role("QA", allowed_tools=READ_ONLY, can_review=True),
    ],
    "agents": [
        {"name": "Ada", "role": "Engineer", "team": "Alpha"},
        {"name": "Bo", "role": "Engineer", "team": "Alpha"},
        {"name": "Cy", "role": "Engineer", "team": "Beta"},  # Beta has no Lead and no QA
        {"name": "Cap", "role": "Captain", "kind": "captain", "personality": "Decisive."},
        {"name": "Lena", "role": "Lead", "team": "Alpha", "kind": "lead"},
        {"name": "Quinn", "role": "QA", "team": "Alpha"},
    ],
}


def fresh_seed() -> dict:
    return json.loads(json.dumps(SEED))


@dataclass(frozen=True)
class Ids:
    project: int = 1
    alpha: int = 1
    beta: int = 2
    ada: int = 1
    bo: int = 2
    cy: int = 3
    cap: int = 4
    lena: int = 5
    quinn: int = 6


@pytest.fixture
def ids() -> Ids:
    return Ids()


@pytest.fixture(scope="session")
def _ready_made(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One database with the tables and the seed data, built once and copied per test.

    Creating the tables writes every table and index separately, which on a slow or busy
    disk costs more than everything else a test does. Copying one finished file costs a
    single write, and leaves each test with its own file-backed database as before.
    """
    database = tmp_path_factory.mktemp("ready-made") / "workforce.db"
    engine = make_engine(f"sqlite:///{database}")
    init_db(engine)
    with session_scope(engine) as session:
        seed(session, fresh_seed())
    with engine.connect() as connection:  # fold the write-ahead log in, so one file is all
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    engine.dispose()
    return database


@pytest.fixture
def engine(tmp_path: Path, _ready_made: Path) -> Iterator[Engine]:
    database = tmp_path / "test.db"
    shutil.copyfile(_ready_made, database)
    engine = make_engine(f"sqlite:///{database}")
    yield engine
    engine.dispose()


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A local bare repository standing in for github.com/acme/demo."""
    bare = tmp_path / "remotes" / "acme" / "demo"
    bare.mkdir(parents=True)
    git(bare, "init", "--bare", "--initial-branch=main")
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "--initial-branch=main")
    (source / "README.md").write_text("# demo\n")
    git(source, "add", "-A")
    git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    git(source, "push", str(bare), "main")
    return bare


Step = str | Callable[[AgentRequest], AgentOutcome]


def shorthand(model: type, text: str) -> dict | None:
    """Translate the terse replies tests are written in into the real reply schema.

    ``"APPROVE: fine"``, ``"CHANGES: x"``, ``"QUESTION: x"``, ``"ANSWER: x"``, ``"ESCALATE"``,
    a JSON plan, and ``NOTE:`` / ``TEAM NOTE:`` / ``CHECK:`` lines. Anything else is returned as
    ``None`` and reaches the system as an unstructured reply, as a misbehaving model's would.
    """
    notes, team_notes, checks, lines = [], [], [], []
    for line in text.splitlines():
        if line.startswith("TEAM NOTE:"):
            team_notes.append(line.removeprefix("TEAM NOTE:").strip())
        elif line.startswith("CHECK:"):
            checks.append(line.removeprefix("CHECK:").strip())
        elif line.startswith("NOTE:"):
            notes.append(line.removeprefix("NOTE:").strip())
        else:
            lines.append(line)
    body = "\n".join(lines).strip()
    base = {"notes": notes, "team_notes": team_notes}

    def after(prefix: str) -> str:
        return body.removeprefix(prefix).lstrip(":").strip()

    if model is ChatReply:
        return {**base, **json.loads(body)} if body.startswith("{") else {**base, "message": body}
    if model is WorkReport:
        if body.startswith("QUESTION:"):
            return {**base, "status": "question", "summary": "", "question": after("QUESTION:")}
        if body.startswith("PACKAGE:"):  # PACKAGE: name@version: why
            wanted, _, why = after("PACKAGE:").partition(": ")
            name, _, version = wanted.rpartition("@")
            return {**base, "status": "package", "summary": "", "question": "",
                    "package_name": name, "package_version": version,
                    "package_reason": why}  # fmt: skip
        if body.startswith("RUN:"):  # RUN: name args | minutes | cores | memory GB | why
            what, minutes, cores, memory, why = (part.strip() for part in after("RUN:").split("|"))
            name, _, args = what.partition(" ")
            return {**base, "status": "run", "summary": "", "question": "", "run_name": name,
                    "run_args": args, "run_minutes": int(minutes), "run_cores": int(cores),
                    "run_memory_gb": float(memory), "run_reason": why}  # fmt: skip
        return {**base, "status": "done", "summary": body, "question": ""}
    if model is Verdict:
        if body.startswith("APPROVE"):
            return {**base, "decision": "approve", "report": after("APPROVE"), "checks": checks}
        if body.startswith("CHANGES:"):
            return {**base, "decision": "changes", "report": after("CHANGES:")}
    if model is Answer:
        if body.startswith("ANSWER:"):
            return {**base, "decision": "answer", "answer": after("ANSWER:"), "note": ""}
        if body.startswith("ESCALATE"):
            return {**base, "decision": "escalate", "answer": "", "note": after("ESCALATE")}
    if model is PackageDecision:
        for word in ("approve", "reject", "escalate"):
            if body.startswith(word.upper()):
                return {**base, "decision": word, "note": after(word.upper())}
    if model is CaptainPlan and body == "STANDARD":
        return {**base, "decision": "standard", "assignments": [], "question": ""}
    if model is StandardPlan and "{" in body:
        return {**base, **json.loads(body)}
    if model in (LeadPlan, CaptainPlan) and "{" in body:
        data = json.loads(body[body.find("{") : body.rfind("}") + 1])
        items = "tasks" if model is LeadPlan else "assignments"
        decision = data.get("decision") or ("question" if "question" in data else "plan")
        return {
            **base,
            "decision": decision,
            "reason": data.get("reason", ""),
            items: data.get(items, []),
            "question": data.get("question", ""),
        } | ({"machine_percent": data.get("machine_percent", 0)} if model is CaptainPlan else {})
    if model in (DrillDesign, Coaching, MorningPoints) and "{" in body:
        return {**base, **json.loads(body)}
    return None


def writes(path: str, summary: str = "Added it.", content: str = "hello\n") -> Step:
    """A scripted step: the agent writes one file and reports a summary."""

    def act(request: AgentRequest) -> AgentOutcome:
        target = request.worktree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return AgentOutcome(ok=True, summary=summary, cost_usd=0.25, turns=3)

    return act


class ScriptedRunner:
    """Stands in for the model: each agent replays its queued replies in order."""

    def __init__(self) -> None:
        self.scripts: dict[str, list[Step]] = {}
        self.calls: list[tuple[str, AgentRequest]] = []

    def script(self, agent: str, *steps: Step) -> None:
        self.scripts.setdefault(agent, []).extend(steps)

    def run(self, request: AgentRequest) -> AgentOutcome:
        name = request.agent
        assert name, request.system_prompt
        self.calls.append((name, request))
        steps = self.scripts.get(name)
        assert steps, f"{name} was run but has no scripted reply left:\n{request.prompt}"
        step = steps.pop(0)
        outcome = AgentOutcome(ok=True, summary=step) if isinstance(step, str) else step(request)
        if outcome.structured is not None:
            return outcome  # the step spelled its reply out in full
        structured = shorthand(request.reply_model, outcome.summary) if outcome.ok else None
        if structured is None:
            return outcome
        return replace(outcome, summary=json.dumps(structured), structured=structured)

    def requests_for(self, agent: str) -> list[AgentRequest]:
        return [request for name, request in self.calls if name == agent]

    @property
    def order(self) -> list[str]:
        return [name for name, _ in self.calls]


class FakeInstaller:
    """Stands in for the installer container: records what it was asked to do."""

    def __init__(self) -> None:
        self.added: list[tuple[Path, PackageSpec]] = []
        self.refreshed: list[str] = []
        self.broken = ""

    def add(self, cwd: Path, package: PackageSpec) -> RunResult:
        self.added.append((cwd, package))
        return RunResult(exit_code=0, output="")

    def refresh(self, project: str) -> None:
        if self.broken:
            raise InstallerError(self.broken)
        self.refreshed.append(project)


SAFE_FACTS = "- Downloads last week: 5,000,000.\n- No known vulnerabilities are recorded."
# One thing unchecked: enough doubt that an agent, not code, has to decide.
UNSURE_FACTS = f"{SAFE_FACTS}\n- The licence could not be checked."


@dataclass
class Harness:
    engine: Engine
    runner: ScriptedRunner
    staff: Staff
    dispatcher: Dispatcher
    remote: Path
    memory_dir: Path
    pulls: list[dict] = field(default_factory=list)
    installer: FakeInstaller = field(default_factory=FakeInstaller)
    facts: dict[str, str] = field(default_factory=dict)  # package name -> what is "known"
    checks: list[dict] = field(default_factory=list)  # what GitHub reports on a pull request

    def drain(self) -> None:
        """Run the dispatcher until there is nothing left to start."""
        for _ in range(50):
            started = self.dispatcher.tick()
            self.dispatcher.wait_idle()
            if not started:
                return
        raise AssertionError("The dispatcher never went idle")

    def task(self, task_id: int) -> Task:
        with Session(self.engine) as session:
            return session.get_one(Task, task_id)

    def remote_branches(self) -> list[str]:
        return git(self.remote, "branch", "--format=%(refname:short)").split()


@pytest.fixture
def make_harness(engine, remote: Path, tmp_path: Path):
    def build(
        *,
        max_review_rounds: int = 3,
        ladder: bool = False,
        model_ladder: tuple[str, ...] = (),
        ci_gate: bool = False,
    ) -> Harness:
        pulls: list[dict] = []
        checks: list[dict] = []  # what GitHub says ran on the pull request; set by tests

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path.endswith("/check-runs"):
                return httpx.Response(200, json={"check_runs": checks})
            if request.method == "GET" and "/pulls/" in request.url.path:
                return httpx.Response(200, json={"head": {"sha": "c0ffee"}})
            pulls.append(json.loads(request.content))
            return httpx.Response(201, json={"html_url": PR_URL})

        tokens = StaticTokenProvider("")
        http = httpx.Client(transport=httpx.MockTransport(handler))
        runner = ScriptedRunner()
        installer, facts = FakeInstaller(), {}
        staff = Staff(
            engine,
            Deps(
                runner=runner,
                git=GitWorkspace(
                    repos_dir=tmp_path / "repos",
                    worktrees_dir=tmp_path / "worktrees",
                    remote_base=str(remote.parent.parent),
                ),
                github=GitHubClient(http, tokens, "https://api.github.test"),
                tokens=tokens,
                memory=MemoryStore(tmp_path / "memory"),
                max_review_rounds=max_review_rounds,
                ladder=ladder,
                model_ladder=model_ladder,
                ci_gate=ci_gate,
                ci_look_seconds=60,
                ci_wait_minutes=30,
                installer=installer,
                package_facts=lambda _kind, name, _version: facts.get(name, UNSURE_FACTS),
            ),
        )
        workflows = [
            Answering(engine, staff),
            Packages(engine, staff),
            Review(engine, staff),
            Integration(engine, staff),
            Training(engine, staff),
            Briefing(engine, staff),
            Planning(engine, staff),
            Execution(engine, staff),
        ]
        dispatcher = Dispatcher(engine, workflows, max_running=1, poll_interval=0.01)
        return Harness(
            engine,
            runner,
            staff,
            dispatcher,
            remote,
            tmp_path / "memory",
            pulls,
            installer,
            facts,
            checks,
        )

    return build


@pytest.fixture
def harness(make_harness) -> Harness:
    return make_harness()
