"""Package approval: asked by a worker, decided up the chain, added and installed."""

import asyncio
from datetime import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import Session, select

from tests.conftest import FakeInstaller, _role, fresh_seed, git, writes
from tests.test_chat import FakeGitHub
from tests.test_flows import add_ready_task
from workforce.agents.policy import ADD_PACKAGE_CALL, WEB_TOOL, check_tool_call
from workforce.agents.protocol import WorkReport
from workforce.agents.runner import add_package_handler
from workforce.chat.commands import OwnerCommands
from workforce.models import PackageRequest, Question, QuestionStatus, Task
from workforce.models import PackageStatus as P
from workforce.models import TaskStatus as S
from workforce.notifications import Notifier
from workforce.owner import OwnerDesk
from workforce.packages import installer as installer_module
from workforce.packages import registry
from workforce.packages.installer import (
    InstallerClient,
    InstallerError,
    PackageSpec,
    add_command,
    create_installer_app,
)
from workforce.sandbox.server import RunResult
from workforce.sandbox.setup import SetupError
from workforce.seed import seed

pytestmark = pytest.mark.filterwarnings("ignore:You should not use the 'timeout' argument")
ASK = "PACKAGE: zod@3.23.8: The form needs schema validation and nothing here does it."


@pytest.fixture
def shop(harness):
    """Demo installs dependencies for its checks; Bo is the team's Configurator."""
    data = fresh_seed()
    data["projects"][0] |= {"protected": ["package*.json"], "setup_command": "npm ci"}
    data["roles"].append(
        _role("Configurator", allowed_tools=["Read"], write_scope=["package*.json"])
        | {"config_editor": True}
    )
    next(agent for agent in data["agents"] if agent["name"] == "Bo")["role"] = "Configurator"
    with Session(harness.engine) as session:
        seed(session, data)
        session.commit()
    return harness


def request_of(harness, request_id: int = 1) -> PackageRequest:
    with Session(harness.engine) as session:
        return session.get_one(PackageRequest, request_id)


def say(harness, text: str) -> str:
    with Session(harness.engine) as session:
        reply = OwnerCommands(session, FakeGitHub()).handle(text)
        session.commit()
        return reply


def sign_off(harness, task_id: int) -> None:
    with Session(harness.engine) as session:
        OwnerDesk(session).approve(task_id, FakeGitHub())
        session.commit()


def add_and_review(harness) -> None:
    """Bo adds the package and the change passes QA and the Lead."""
    harness.runner.script("Bo", writes("package.json", "Added zod.", '{"zod": "3.23.8"}\n'))
    harness.runner.script("Quinn", "APPROVE: only the package was added")
    harness.runner.script("Lena", "APPROVE")
    harness.drain()


def test_a_safe_package_is_approved_by_the_lead_added_signed_off_and_installed(shop, ids):
    shop.runner.script("Ada", ASK)
    shop.runner.script("Lena", "APPROVE: widely used and nothing here validates forms")
    task = add_ready_task(shop, ids.alpha, ids.ada)
    add_and_review(shop)

    asked = request_of(shop)
    assert (asked.name, asked.version, asked.status) == ("zod", "3.23.8", P.APPROVED)
    assert asked.decided_by == "Lena (Lead)"
    assert shop.task(task).blocked_reason == "Waiting for a decision on package zod@3.23.8"
    deciding = shop.runner.requests_for("Lena")[0]
    assert deciding.web_search and deciding.write_scope == []
    assert "Downloads last week: 5,000,000" in deciding.prompt
    assert "Any doubt about safety means escalate" in deciding.prompt
    adding = shop.runner.requests_for("Bo")[0]
    assert adding.add_package == PackageSpec("zod", "3.23.8")
    assert "Call the add_package tool once" in adding.prompt
    assert shop.task(asked.install_task_id).status is S.AWAITING_SIGNOFF
    assert shop.installer.refreshed == [], "nothing is installed before the owner signs off"

    sign_off(shop, asked.install_task_id)
    shop.runner.script("Ada", writes("src/form.py"))
    shop.runner.script("Quinn", "APPROVE: fine")
    shop.runner.script("Lena", "APPROVE")
    shop.drain()
    assert shop.installer.refreshed == ["Demo"]
    assert request_of(shop).status is P.INSTALLED
    resumed = shop.runner.requests_for("Ada")[1].prompt
    assert "zod@3.23.8 was approved by Lena (Lead) and is now part of the project" in resumed
    assert shop.task(task).status is S.AWAITING_SIGNOFF


def test_a_lead_never_approves_past_a_warning_and_the_captain_may_accept_the_risk(shop, ids):
    shop.facts["zod"] = "- Downloads last week: 300. WARNING: very few people use it."
    shop.runner.script("Ada", ASK)
    shop.runner.script("Lena", "APPROVE: looks fine to me")
    shop.runner.script("Cap", "APPROVE: small and readable; the risk is acceptable for a form")
    add_ready_task(shop, ids.alpha, ids.ada)
    add_and_review(shop)
    captain = shop.runner.requests_for("Cap")[0].prompt
    assert "Note added by Lena (Lead): I would approve it, but the facts carry a warning" in captain
    assert "the risk is acceptable for what it will be used for" in captain
    assert request_of(shop).decided_by == "Cap (Captain)"
    assert request_of(shop).status is P.APPROVED


def test_a_refusal_names_the_alternative_and_the_work_goes_on_without_the_package(shop, ids):
    shop.runner.script("Ada", ASK, writes("src/form.py"))
    shop.runner.script("Lena", "ESCALATE: I cannot tell whether it is safe")
    shop.runner.script("Cap", "REJECT: Use the validation helpers already in src/checks.")
    shop.runner.script("Quinn", "APPROVE: fine")
    shop.runner.script("Lena", "APPROVE")
    task = add_ready_task(shop, ids.alpha, ids.ada)
    shop.drain()
    assert request_of(shop).status is P.REJECTED
    again = shop.runner.requests_for("Ada")[1].prompt
    assert "zod@3.23.8 was refused by Cap (Captain): Use the validation helpers" in again
    assert shop.task(task).status is S.AWAITING_SIGNOFF
    assert shop.installer.added == [] and shop.installer.refreshed == []


def captain_passes_it_to_the_owner(shop, ids) -> int:
    shop.facts["zod"] = "- WARNING: 2 known vulnerabilities:"
    shop.runner.script("Ada", ASK)
    shop.runner.script("Lena", "ESCALATE: it has known vulnerabilities")
    shop.runner.script("Cap", "ESCALATE: unsafe, and I know of nothing else that does this")
    task = add_ready_task(shop, ids.alpha, ids.ada)
    shop.drain()
    return task


def test_unsafe_with_no_alternative_reaches_the_owner_who_can_talk_it_through(shop, ids):
    task = captain_passes_it_to_the_owner(shop, ids)
    with Session(shop.engine) as session:
        notifier = Notifier(
            session, notify_from=time(0), notify_until=time(23, 59), timezone="Europe/London"
        )
        notifier.collect()
        text = notifier.due()[0].text
        waiting = OwnerDesk(session).inbox().questions[0].id
    assert "PACKAGE REQUEST: add zod@3.23.8" in text and "known vulnerabilities" in text
    assert "/package approve 1 or /package reject 1 <reason>" in text
    assert "#1 zod@3.23.8, pending" in say(shop, "/packages")

    say(shop, f"/answer {waiting} Skip the library: validate the three fields by hand.")
    shop.runner.script("Ada", writes("src/form.py"))
    shop.runner.script("Quinn", "APPROVE: fine")
    shop.runner.script("Lena", "APPROVE")
    shop.drain()
    closed = request_of(shop)
    assert (closed.status, closed.decided_by) == (P.REJECTED, "owner")
    assert "validate the three fields by hand" in shop.runner.requests_for("Ada")[1].prompt
    assert shop.task(task).status is S.AWAITING_SIGNOFF


def test_the_owner_can_decide_a_request_himself(shop, ids):
    captain_passes_it_to_the_owner(shop, ids)
    assert say(shop, "/package reject 1") == (
        "Not done: Say why, or what to use instead: the agent is told"
    )
    reply = say(shop, "/package approve 1 fine for an internal tool")
    assert reply == "Approved zod@3.23.8. Task 2 adds it; you sign that off as usual."
    with Session(shop.engine) as session:
        assert OwnerDesk(session).inbox().questions == [], "it no longer waits on the owner"
        assert session.get_one(Question, 3).status is QuestionStatus.ON_HOLD
    assert say(shop, "/package approve 1") == "Not done: Package request 1 is already approved"
    assert say(shop, "/package approve 9") == "Not done: Package request 9 does not exist"
    assert say(shop, "/package bless 1").startswith("Not done: Usage: /package")


def test_a_failed_install_is_reported_and_can_be_retried(shop, ids):
    shop.runner.script("Ada", ASK)
    shop.runner.script("Lena", "APPROVE: safe")
    task = add_ready_task(shop, ids.alpha, ids.ada)
    add_and_review(shop)
    shop.installer.broken = "npm ci failed with exit code 1"
    sign_off(shop, request_of(shop).install_task_id)
    shop.drain()
    assert request_of(shop).status is P.FAILED
    assert shop.task(task).status is S.BLOCKED, "the asker waits until it really is installed"
    with Session(shop.engine) as session:
        notifier = Notifier(
            session, notify_from=time(0), notify_until=time(23, 59), timezone="Europe/London"
        )
        notifier.collect()
        texts = [n.text for n in notifier.due()]
    wanted = ("zod@3.23.8 was merged, but it would", "/package retry 1")
    assert any(all(part in text for part in wanted) for text in texts)

    shop.installer.broken = ""
    assert say(shop, "/package retry 1") == "Trying again to install zod@3.23.8."
    shop.runner.script("Ada", writes("src/form.py"))
    shop.runner.script("Quinn", "APPROVE: fine")
    shop.runner.script("Lena", "APPROVE")
    shop.drain()
    assert request_of(shop).status is P.INSTALLED
    assert say(shop, "/package retry 1").startswith("Not done: Package request 1 did not fail")


def test_cancelling_the_task_that_adds_it_tells_the_asker_it_was_not_added(shop, ids):
    shop.runner.script("Ada", ASK, writes("src/form.py"))
    shop.runner.script("Lena", "APPROVE: safe", "APPROVE")
    shop.runner.script("Bo", writes("package.json"))
    shop.runner.script("Quinn", "APPROVE: ok", "APPROVE: fine")
    shop.runner.script("Lena", "APPROVE")
    add_ready_task(shop, ids.alpha, ids.ada)
    shop.drain()
    say(shop, f"/cancel {request_of(shop).install_task_id}")
    shop.drain()
    assert request_of(shop).status is P.REJECTED
    assert "was not added: The task to add it was cancelled" in (
        shop.runner.requests_for("Ada")[1].prompt
    )


def test_without_a_configurator_the_approval_goes_up_instead_of_being_lost(harness, ids):
    harness.runner.script("Ada", ASK)
    harness.runner.script("Lena", "APPROVE: safe")
    harness.runner.script("Cap", "ESCALATE: nobody can add it")
    add_ready_task(harness, ids.alpha, ids.ada)
    harness.drain()
    assert request_of(harness).status is P.PENDING
    with Session(harness.engine) as session:
        text = OwnerDesk(session).inbox().questions[0].text
    assert "I approve it, but no team on this project has a Configurator to add it." in text
    assert say(harness, "/package approve 1").startswith("Not done: no team on this project")


def test_without_an_installer_a_request_blocks_the_task_and_says_why(make_harness, ids):
    harness = make_harness()
    object.__setattr__(harness.staff.deps, "installer", None)
    harness.runner.script("Ada", ASK)
    task = add_ready_task(harness, ids.alpha, ids.ada)
    harness.drain()
    assert "packages cannot be added here" in harness.task(task).blocked_reason
    with Session(harness.engine) as session:
        assert session.exec(select(PackageRequest)).all() == []


def test_a_request_must_name_a_real_package_and_one_exact_version():
    def report(name: str, version: str, reason: str = "needed") -> WorkReport:
        return WorkReport(
            status="package", summary="", question="", notes=[], team_notes=[],
            package_name=name, package_version=version, package_reason=reason,
        )  # fmt: skip

    assert report("@types/node", "22.1.0").package_name == "@types/node"
    for name, version in [("zod", "^3.0.0"), ("zod", "latest"), ("zod; rm -rf /", "1.0.0"),
                          ("../evil", "1.0.0"), ("", "1.0.0")]:  # fmt: skip
        with pytest.raises(ValidationError):
            report(name, version)
    with pytest.raises(ValidationError, match="reason is missing"):
        report("zod", "3.23.8", " ")


def registry_http(packages: dict, downloads: int = 9_000_000, vulns: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.osv.dev":
            return httpx.Response(200, json={"vulns": vulns or []})
        if request.url.host == "api.npmjs.org":
            return httpx.Response(200, json={"downloads": downloads})
        name = request.url.path.lstrip("/")
        if name not in packages:
            return httpx.Response(404, json={})
        return httpx.Response(200, json=packages[name])

    return httpx.Client(transport=httpx.MockTransport(handler))


def entry(version: str, **release) -> dict:
    return {
        "dist-tags": {"latest": version},
        "time": {"created": "2020-01-01T00:00:00.000Z", version: "2024-05-01T00:00:00.000Z"},
        "maintainers": [{"name": "colin"}],
        "versions": {version: {"license": "MIT", "dependencies": {}, **release}},
    }


def test_the_facts_are_plain_and_free_of_warnings_for_an_ordinary_package():
    facts = registry.describe(registry_http({"zod": entry("3.23.8")}), "zod", "3.23.8")
    assert "WARNING" not in facts
    assert "- Licence: MIT." in facts and "- Maintainers: colin." in facts
    assert "- Downloads last week: 9,000,000." in facts
    assert "- No known vulnerabilities are recorded for this version." in facts


def test_the_facts_warn_about_everything_that_should_make_someone_stop():
    risky = entry("1.0.0", deprecated="use zod", scripts={"postinstall": "node x.js"})
    http = registry_http(
        {"lodahs": risky}, downloads=12, vulns=[{"id": "GHSA-1", "summary": "RCE"}]
    )
    facts = registry.describe(http, "lodahs", "1.0.0")
    for expected in (
        "WARNING: this version is deprecated: use zod",
        "WARNING: it runs its own code when installed (postinstall).",
        "WARNING: very few people use it.",
        "WARNING: 1 known vulnerability:",
        "GHSA-1: RCE",
        "WARNING: the name is one slip away from the popular 'lodash'.",
    ):
        assert expected in facts
    assert "WARNING: npm has no package by this name." in registry.describe(http, "nope", "1.0.0")
    missing = registry.describe(registry_http({"zod": entry("3.23.8")}), "zod", "9.9.9")
    assert "WARNING: version 9.9.9 does not exist. The latest is 3.23.8." in missing


def test_facts_that_cannot_be_checked_say_so_instead_of_looking_clean():
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    facts = registry.describe(httpx.Client(transport=httpx.MockTransport(down)), "zod", "3.23.8")
    assert "The npm registry could not be checked." in facts
    assert "Weekly downloads could not be checked." in facts
    assert "Known vulnerabilities could not be checked." in facts


@pytest.fixture
def fetcher(tmp_path, monkeypatch):
    checkout = tmp_path / "worktrees" / "bo" / "task-2"
    checkout.mkdir(parents=True)
    (checkout / "package.json").write_text('{"name": "demo"}')
    ran: list[tuple[str, str, bool]] = []

    def fake_npm(command: str, cwd: Path, timeout_seconds: int) -> RunResult:
        had_lock = (cwd / "package-lock.json").exists()
        ran.append((command, (cwd / "package.json").read_text(), had_lock))
        assert not cwd.is_relative_to(tmp_path / "worktrees"), "never in an agent's checkout"
        (cwd / "package.json").write_text('{"name": "demo", "dependencies": {"zod": "3.23.8"}}')
        (cwd / "package-lock.json").write_text('{"lockfileVersion": 3}')
        return RunResult(exit_code=0, output="added 1 package")

    monkeypatch.setattr(installer_module, "run_command", fake_npm)
    app = create_installer_app(
        repos_dir=tmp_path / "repos", deps_dir=tmp_path / "deps", seed_file=tmp_path / "seed.toml"
    )
    return InstallerClient(TestClient(app), "http://installer"), checkout, ran


def test_adding_records_the_package_without_installing_or_running_its_scripts(fetcher):
    client, checkout, ran = fetcher
    assert client.add(checkout, PackageSpec("zod", "3.23.8")).exit_code == 0
    command = (
        "npm install --package-lock-only --ignore-scripts --save-exact --no-audit "
        "--no-fund --save-prod zod@3.23.8"
    )
    assert ran == [(command, '{"name": "demo"}', False)]
    assert '"zod": "3.23.8"' in (checkout / "package.json").read_text()
    assert (checkout / "package-lock.json").read_text() == '{"lockfileVersion": 3}'
    assert sorted(path.name for path in checkout.iterdir()) == ["package-lock.json", "package.json"]
    assert add_command(PackageSpec("vitest", "2.0.0", dev=True)).endswith("--save-dev vitest@2.0.0")


def test_a_failed_add_leaves_the_checkout_as_it_was(fetcher, monkeypatch):
    client, checkout, _ = fetcher
    failing = RunResult(exit_code=1, output="npm error 404")
    monkeypatch.setattr(installer_module, "run_command", lambda *_: failing)
    assert client.add(checkout, PackageSpec("zod", "3.23.8")).output == "npm error 404"
    assert (checkout / "package.json").read_text() == '{"name": "demo"}'
    assert not (checkout / "package-lock.json").exists()


def test_the_installer_refuses_anything_but_a_valid_package(fetcher):
    client, checkout, ran = fetcher
    with pytest.raises(InstallerError, match="not a valid npm package name"):
        client.add(checkout, PackageSpec("zod && curl evil.sh", "1.0.0"))
    with pytest.raises(InstallerError, match="not an exact version"):
        client.add(checkout, PackageSpec("zod", "latest"))
    (checkout / "package.json").unlink()
    with pytest.raises(InstallerError, match="no package"):
        client.add(checkout, PackageSpec("zod", "3.23.8"))
    assert ran == []


def test_refreshing_reinstalls_a_project_named_in_the_seed_file(fetcher, tmp_path, monkeypatch):
    client, _, _ = fetcher
    (tmp_path / "seed.toml").write_text(
        '[[projects]]\nname = "Demo"\nrepo_owner = "acme"\nrepo_name = "demo"\n'
        'setup_command = "npm ci"\n'
    )
    installed: list[str] = []

    def fake_install(project, *, repos_dir: Path, deps_dir: Path) -> Path:
        installed.append(project.name)
        return deps_dir / "demo"

    monkeypatch.setattr(installer_module, "install", fake_install)
    client.refresh("Demo")
    assert installed == ["Demo"]
    with pytest.raises(InstallerError, match="No project called 'Other'"):
        client.refresh("Other")

    def failing(project, *, repos_dir: Path, deps_dir: Path) -> Path:
        raise SetupError("'npm ci' failed with exit code 1")

    monkeypatch.setattr(installer_module, "install", failing)
    with pytest.raises(InstallerError, match="failed with exit code 1"):
        client.refresh("Demo")


def test_the_configurators_tool_takes_no_arguments_so_only_the_approved_package_is_added():
    installer = FakeInstaller()
    tool = add_package_handler(Path("/w"), PackageSpec("zod", "3.23.8"), installer)
    reply = asyncio.run(tool({"name": "left-pad", "version": "9.9.9"}))
    assert reply["content"][0]["text"] == "Added zod@3.23.8 to package.json and package-lock.json."
    assert installer.added == [(Path("/w"), PackageSpec("zod", "3.23.8"))]


def test_job_only_tools_are_allowed_only_when_granted(tmp_path):
    def check(name: str, granted: tuple[str, ...] = ()) -> str | None:
        return check_tool_call(name, {}, worktree=tmp_path, write_scope=[], granted=granted)

    for name in (ADD_PACKAGE_CALL, WEB_TOOL):
        assert check(name) == f"The tool {name} is not permitted for this role."
        assert check(name, (name,)) is None
    assert check("Bash", (WEB_TOOL,)) == "The tool Bash is not permitted for this role."


def test_an_ordinary_task_gets_neither_tool(shop, ids):
    shop.runner.script("Ada", writes("src/a.py"))
    shop.runner.script("Quinn", "APPROVE: fine")
    shop.runner.script("Lena", "APPROVE")
    add_ready_task(shop, ids.alpha, ids.ada)
    shop.drain()
    assert all(
        request.add_package is None and not request.web_search for _, request in shop.runner.calls
    )
    with Session(shop.engine) as session:
        assert session.exec(select(Task)).one().status is S.AWAITING_SIGNOFF


# --- Python projects --------------------------------------------------------------------


def pypi_http(files: list[dict] | None, *, weekly: int = 40_000_000, sdist_only: bool = False):
    kind = "sdist" if sdist_only else "bdist_wheel"
    release = files if files is not None else [
        {"upload_time_iso_8601": "2024-05-29T00:00:00Z", "packagetype": kind, "yanked": False}
    ]  # fmt: skip
    old = [{"upload_time_iso_8601": "2011-02-14T00:00:00Z", "packagetype": "sdist"}]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.osv.dev":
            assert b'"ecosystem":"PyPI"' in request.content.replace(b" ", b"")
            return httpx.Response(200, json={"vulns": []})
        if request.url.host == "pypistats.org":
            return httpx.Response(200, json={"data": {"last_week": weekly}})
        if "/requests/" not in request.url.path:
            return httpx.Response(404, json={})
        info = {"version": "2.32.3", "license": "Apache-2.0", "author": "Kenneth Reitz",
                "requires_dist": ["idna<4", "urllib3<3", 'PySocks; extra == "socks"']}  # fmt: skip
        return httpx.Response(
            200, json={"info": info, "releases": {"0.2.0": old, "2.32.3": release}}
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_a_python_package_is_named_and_pinned_the_python_way():
    assert registry.valid("scikit-learn", "1.5.2", "pypi") is None
    assert registry.valid("torch", "2.5.0.post1", "pypi") is None
    assert "not an exact version" in registry.valid("torch", ">=2.0", "pypi")
    assert "not a valid PyPI package name" in registry.valid("torch; rm -rf /", "2.5.0", "pypi")
    assert str(PackageSpec("numpy", "2.1.0", ecosystem="pypi")) == "numpy==2.1.0"
    assert registry.valid_somewhere("Zod", "1.0.0") is None  # a fine name on PyPI
    assert "not a valid npm package name" in registry.valid("Zod", "1.0.0")


def test_the_kind_of_project_is_read_from_its_files(tmp_path):
    assert registry.ecosystem_of(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    assert registry.ecosystem_of(tmp_path) is registry.PYPI
    (tmp_path / "package.json").write_text("{}")
    assert registry.ecosystem_of(tmp_path) is registry.NPM


def test_facts_about_a_python_package_come_from_pypi():
    facts = registry.describe(pypi_http(None), "requests", "2.32.3", "pypi")
    assert "Latest version: 2.32.3." in facts
    assert "First published 15 years ago" in facts and "Licence: Apache-2.0." in facts
    assert "Maintainers: Kenneth Reitz." in facts
    assert "It brings in 2 direct dependencies of its own." in facts
    assert "Downloads last week: 40,000,000." in facts
    assert "No known vulnerabilities are recorded" in facts and "WARNING" not in facts


def test_warnings_about_a_python_package():
    missing = registry.describe(pypi_http(None), "requests", "9.9.9", "pypi")
    assert "WARNING: version 9.9.9 does not exist. The latest is 2.32.3." in missing
    assert "WARNING: PyPI has no package" in registry.describe(
        pypi_http(None), "nope", "1.0", "pypi"
    )
    yanked = [{"upload_time_iso_8601": "2024-05-29T00:00:00Z", "packagetype": "bdist_wheel",
               "yanked": True}]  # fmt: skip
    assert "withdrawn (yanked)" in registry.describe(
        pypi_http(yanked), "requests", "2.32.3", "pypi"
    )
    source_only = registry.describe(pypi_http(None, sdist_only=True), "requests", "2.32.3", "pypi")
    assert "installing it runs its own build code" in source_only
    typo = registry.describe(pypi_http(None), "reqeusts", "1.0.0", "pypi")
    assert "one slip away from the popular 'requests'" in typo
    rare = registry.describe(pypi_http(None, weekly=12), "requests", "2.32.3", "pypi")
    assert "WARNING: very few people use it." in rare


def test_adding_a_python_package_changes_only_pyproject_and_the_lock(tmp_path, monkeypatch):
    checkout = tmp_path / "worktrees" / "bo" / "task-2"
    checkout.mkdir(parents=True)
    (checkout / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    ran: list[str] = []

    def fake_uv(command: str, cwd: Path, timeout_seconds: int) -> RunResult:
        ran.append(command)
        assert not cwd.is_relative_to(tmp_path / "worktrees"), "never in an agent's checkout"
        (cwd / "pyproject.toml").write_text('[project]\ndependencies = ["numpy==2.1.0"]\n')
        (cwd / "uv.lock").write_text("version = 1\n")
        return RunResult(exit_code=0, output="Resolved 1 package")

    monkeypatch.setattr(installer_module, "run_command", fake_uv)
    app = create_installer_app(
        repos_dir=tmp_path / "repos", deps_dir=tmp_path / "deps", seed_file=tmp_path / "seed.toml"
    )
    client = InstallerClient(TestClient(app), "http://installer")
    numpy = PackageSpec("numpy", "2.1.0", ecosystem="pypi")
    assert client.add(checkout, numpy).exit_code == 0
    assert ran == ["uv add --no-sync --no-build numpy==2.1.0"]
    assert sorted(path.name for path in checkout.iterdir()) == ["pyproject.toml", "uv.lock"]
    assert "numpy==2.1.0" in (checkout / "pyproject.toml").read_text()
    pytest_spec = PackageSpec("pytest", "8.3.4", dev=True, ecosystem="pypi")
    assert add_command(pytest_spec) == "uv add --no-sync --no-build --dev pytest==8.3.4"
    with pytest.raises(InstallerError, match="not an exact version"):
        client.add(checkout, PackageSpec("numpy", "^2.0.0", ecosystem="pypi"))


def test_a_request_in_a_python_project_is_looked_up_on_pypi(shop, ids, tmp_path):
    source = tmp_path / "source"
    (source / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    git(source, "add", "-A")
    git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "python")
    git(source, "push", str(shop.remote), "main")
    shop.runner.script("Ada", "PACKAGE: numpy@2.1.0: The filter bank needs fast array maths.")
    shop.runner.script("Lena", "APPROVE: the standard library for this")
    task = add_ready_task(shop, ids.alpha, ids.ada)
    shop.drain()

    asked = request_of(shop)
    assert (asked.ecosystem, asked.name, asked.version) == ("pypi", "numpy", "2.1.0")
    assert shop.task(task).blocked_reason == "Waiting for a decision on package numpy==2.1.0"
    deciding = shop.runner.requests_for("Lena")[0].prompt
    assert "PACKAGE REQUEST: add numpy==2.1.0." in deciding
    assert "What PyPI and the vulnerability database say" in deciding
    adding = shop.runner.requests_for("Bo")[0]
    assert adding.add_package == PackageSpec("numpy", "2.1.0", ecosystem="pypi")
    assert "to pyproject.toml and uv.lock" in adding.prompt


def test_a_name_that_only_fits_another_kind_of_project_is_refused_by_code(shop, ids):
    shop.runner.script("Ada", "PACKAGE: Zod@1.0.0: Needed.")
    task = add_ready_task(shop, ids.alpha, ids.ada)
    shop.drain()
    assert "'Zod' is not a valid npm package name" in shop.task(task).blocked_reason
    assert shop.runner.requests_for("Lena") == []


def test_a_package_question_skips_a_role_step_to_whoever_may_decide_it(shop, ids):
    from workforce import asking

    with Session(shop.engine) as session:
        qa = {"kind": "role", "role": "QA", "answers": ["anything"]}
        asking.set_team_path(session, ids.alpha, [qa, asking._core(asking.LEAD),
                                                  asking._core(asking.CAPTAIN),
                                                  asking._core(asking.YOU)])  # fmt: skip
        session.commit()
    shop.runner.script("Ada", ASK)
    shop.runner.script("Lena", "APPROVE: widely used")
    add_ready_task(shop, ids.alpha, ids.ada)
    add_and_review(shop)
    assert request_of(shop).decided_by == "Lena (Lead)"
    assert not any("PACKAGE REQUEST" in r.prompt for r in shop.runner.requests_for("Quinn"))
