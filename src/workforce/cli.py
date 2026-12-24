"""Command line entry point: ``workforce --help``."""

import logging
import signal
import sqlite3
import sys
import threading
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import httpx
import typer
import uvicorn
from sqlalchemy import Engine
from sqlmodel import col, func, select

from workforce import deletion, fresh, machine, staffing, teams
from workforce import doctor as health
from workforce import inbox as inbox_items
from workforce.agents.runner import ClaudeAgentRunner
from workforce.api.app import create_app
from workforce.board.service import Board, BoardError
from workforce.chain import OWNER, ChainOfCommand
from workforce.config import Settings, get_settings
from workforce.db import init_db, make_engine, session_scope
from workforce.discord.bot import DiscordBot
from workforce.discord.client import DiscordClient
from workforce.dispatcher import Dispatcher
from workforce.fitness.drills import CAPTAIN, LEAD, QA, WORKER
from workforce.fitness.test import FitnessTest, coach_drills
from workforce.github.auth import build_token_provider
from workforce.github.client import GitHubClient
from workforce.labels import agent_label
from workforce.memory import MemoryStore
from workforce.models import Project, TaskStatus, Transcript, pk
from workforce.office_life import Weather
from workforce.owner import OwnerDesk
from workforce.packages import registry
from workforce.packages.installer import InstallerClient, create_installer_app
from workforce.reports import signoff_reports, task_report
from workforce.runs import service as runs
from workforce.runs.queue import QueuedSandbox, RunQueue
from workforce.sandbox.client import SandboxClient
from workforce.sandbox.server import create_sandbox_app
from workforce.sandbox.setup import SetupError, install, project_from_seed
from workforce.seed import seed_from_file
from workforce.style import owner_style, set_owner_style
from workforce.training import admin
from workforce.training.workflow import Training
from workforce.workflows.answering import Answering
from workforce.workflows.base import Deps, Staff
from workforce.workflows.binder import Binder
from workforce.workflows.briefing import Briefing
from workforce.workflows.designing import Designing
from workforce.workflows.execution import Execution
from workforce.workflows.integration import Integration
from workforce.workflows.morning import Morning
from workforce.workflows.packages import Packages
from workforce.workflows.planning import Planning
from workforce.workflows.review import Review
from workforce.workspace.git import GitWorkspace

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _engine(settings: Settings) -> Engine:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    init_db(engine)
    return engine


@app.command()
def seed(path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)]) -> None:
    """Create or update projects, teams, roles and agents from a TOML file."""
    settings = get_settings()
    with session_scope(_engine(settings)) as session:
        seed_from_file(session, path)
        changes = staffing.Overlay(settings.office_changes_path)
        staffing.apply_overlay(session, changes)
        deletion.apply_deletions(session, changes)
    typer.echo(f"Seeded from {path}")


@app.command("fresh-start")
def fresh_start(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    yes: Annotated[bool, typer.Option("--yes", help="Confirm.")] = False,
) -> None:
    """Make the office match the seed file and clear out the rest. Training, history,
    workspaces, settings and memory are kept; the database is backed up first."""
    if not yes:
        raise typer.BadParameter(
            "This retires every team and removes every agent the seed file does not name, "
            "and removes other people with all of theirs. Stop the office first "
            "(docker compose down), then pass --yes."
        )
    settings = get_settings()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    engine = _engine(settings)
    database = settings.database_path
    copy = database.with_name(f"{database.stem}.before-fresh-start-{stamp}{database.suffix}")
    with sqlite3.connect(database) as source, sqlite3.connect(copy) as target:
        source.backup(target)  # a consistent copy, even of a database in WAL mode
    changes = settings.office_changes_path
    kept = changes.with_name(f"{changes.stem}.before-fresh-start-{stamp}{changes.suffix}")
    if changes.exists():
        changes.rename(kept)
    try:
        with session_scope(engine) as session:
            report = fresh.fresh_start(
                session,
                tomllib.loads(path.read_text()),
                staffing.Overlay(kept if kept.exists() else None),
                staffing.Overlay(changes),
            )
    except Exception:
        changes.unlink(missing_ok=True)
        if kept.exists():
            kept.rename(changes)  # nothing was changed: the office's changes go back
        raise
    for line in report.lines():
        typer.echo(line)
    typer.echo(
        f"Backed up the database to {copy}"
        + (f" and the office's changes to {kept}" if kept.exists() else "")
    )
    typer.echo("Start the office again: docker compose up -d")


@app.command("reset-db")
def reset_db(yes: Annotated[bool, typer.Option("--yes", help="Confirm deletion.")] = False) -> None:
    """Delete the database (board, questions, history). Memory files and repos are kept."""
    if not yes:
        raise typer.BadParameter("This deletes all board data. Pass --yes to confirm.")
    database = get_settings().database_path
    for path in (
        database,
        database.with_name(database.name + "-wal"),
        database.with_name(database.name + "-shm"),
    ):
        path.unlink(missing_ok=True)
    typer.echo(f"Deleted {database}. Run `workforce seed` next.")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the board API."""
    settings = get_settings()
    weather = Weather(httpx.Client(timeout=6), settings.office_latitude, settings.office_longitude)
    app_ = create_app(
        _engine(settings),
        monthly_cap_usd=settings.monthly_cap_usd,
        timezone=settings.timezone,
        weather=weather,
        password=settings.office_password,
        overlay=settings.office_changes_path,
        github=lambda: _github(settings),
        max_running_agents=settings.max_running_agents,
        models=settings.models,
        owner_name=settings.owner_name,
        memory=MemoryStore(settings.memory_dir.resolve()),
    )
    uvicorn.run(app_, host=host, port=port)


@app.command()
def sandbox(host: str = "0.0.0.0", port: int = 8100) -> None:
    """Run the sandbox service that executes agents' checks. Runs in its own container."""
    settings = get_settings()
    app_ = create_sandbox_app(worktrees_dir=settings.worktrees_dir, deps_dir=settings.deps_dir)
    uvicorn.run(app_, host=host, port=port)


@app.command()
def installer(
    host: str = "0.0.0.0",
    port: int = 8200,
    seed_file: Annotated[Path, typer.Option(help="The seed file naming the projects.")] = Path(
        "/config/seed.toml"
    ),
) -> None:
    """Run the service that fetches approved packages. Runs in its own container."""
    settings = get_settings()
    app_ = create_installer_app(
        repos_dir=settings.repos_dir, deps_dir=settings.deps_dir, seed_file=seed_file
    )
    uvicorn.run(app_, host=host, port=port)


@app.command()
def fetch(project: str) -> None:
    """Download a project's repository now, instead of waiting for its first task."""
    settings = get_settings()
    with session_scope(_engine(settings)) as session:
        wanted = project.strip().lower()
        found = next((p for p in session.exec(select(Project)) if p.name.lower() == wanted), None)
        if found is None:
            typer.echo(
                f"Not done: there is no project called {project!r}. Seed it first.", err=True
            )
            raise typer.Exit(1)
        owner, repo = found.repo_owner, found.repo_name
    http = httpx.Client(timeout=30)
    git = GitWorkspace(
        repos_dir=settings.repos_dir.resolve(),
        worktrees_dir=settings.worktrees_dir.resolve(),
        remote_base=settings.github_base_url,
    )
    try:
        clone = git.sync_clone(owner, repo, token=build_token_provider(settings, http).token())
    except Exception as exc:  # whatever git or GitHub said, the owner needs to read it
        typer.echo(
            f"Not done: could not download {owner}/{repo}: {exc}\n"
            "Check that your GitHub App has access to this repository.",
            err=True,
        )
        raise typer.Exit(1) from exc
    typer.echo(f"Downloaded {owner}/{repo} to {clone}")


@app.command()
def doctor() -> None:
    """Check the setup and say what to fix: GitHub, repositories, dependencies, teams."""
    settings = get_settings()
    http = httpx.Client(timeout=15)
    tokens = build_token_provider(settings, http)
    git = GitWorkspace(
        repos_dir=settings.repos_dir.resolve(),
        worktrees_dir=settings.worktrees_dir.resolve(),
        remote_base=settings.github_base_url,
    )

    def answers(url: str, path: str) -> str:
        if not url:
            return health.NOT_FROM_HERE
        try:
            http.get(f"{url.rstrip('/')}/{path}").raise_for_status()
        except httpx.HTTPError as exc:
            return f"does not answer ({type(exc).__name__})"
        return ""

    probes = health.Probes(
        github_token=tokens.token,
        repo_problem=lambda owner, repo: git.reachable(owner, repo, token=tokens.token()),
        is_cloned=git.is_cloned,
        sandbox_problem=lambda: answers(settings.sandbox_url, "limits"),
        installer_problem=lambda: answers(settings.installer_url, "health"),
        deps_dir=settings.deps_dir,
        repos_dir=settings.repos_dir,
        office_password=bool(settings.office_password),
    )
    with session_scope(_engine(settings)) as session:
        findings = health.examine(session, probes)
    typer.echo(health.report(findings))
    if any(not finding.ok for finding in findings):
        raise typer.Exit(1)


@app.command("sandbox-setup")
def sandbox_setup(
    project: str,
    seed_file: Annotated[Path, typer.Option(help="The seed file naming the project.")] = Path(
        "/config/seed.toml"
    ),
) -> None:
    """Install a project's dependencies for the sandbox. Needs the internet; you run it."""
    settings = get_settings()
    try:
        chosen = project_from_seed(seed_file, project)
        home = install(chosen, repos_dir=settings.repos_dir, deps_dir=settings.deps_dir)
    except SetupError as exc:
        typer.echo(f"Not done: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Installed {', '.join(chosen.deps) or 'dependencies'} for {chosen.name} in {home}")


@app.command()
def tell(text: str) -> None:
    """Ask the Captain for something."""
    with session_scope(_engine(get_settings())) as session:
        directive = OwnerDesk(session).direct(text)
        typer.echo(f"Directive {directive.id} sent to the Captain")


@app.command()
def error(
    message: Annotated[
        str, typer.Argument(help="The error message. Use - to read it from standard input.")
    ] = "-",
) -> None:
    """Give the Captain an error to get fixed. It goes ahead of other waiting work."""
    text = sys.stdin.read() if message == "-" else message
    with session_scope(_engine(get_settings())) as session:
        directive = OwnerDesk(session).report_error(text)
        typer.echo(f"Error report {directive.id} sent to the Captain, marked urgent")


@app.command()
def report(
    task_id: Annotated[int | None, typer.Argument(help="One task; omit for all sign-offs.")] = None,
) -> None:
    """Show what changed and what to check yourself, for tasks awaiting sign-off."""
    with session_scope(_engine(get_settings())) as session:
        if task_id is not None:
            typer.echo(task_report(session, Board(session).get_task(task_id)))
            return
        reports = signoff_reports(session)
        typer.echo("\n\n".join(reports) if reports else "Nothing is waiting for sign-off.")


@app.command()
def answer(question_id: int, text: str) -> None:
    """Answer a question that is waiting on you."""
    with session_scope(_engine(get_settings())) as session:
        OwnerDesk(session).answer(question_id, text)
        typer.echo(f"Answered question {question_id}")


@app.command()
def inbox() -> None:
    """Show everything waiting on you."""
    with session_scope(_engine(get_settings())) as session:
        items = OwnerDesk(session).inbox()
        stuck = inbox_items.stuck_in_training(session)
        if items.is_empty and not stuck:
            typer.echo("Nothing needs you right now.")
        for question in items.questions:
            asker = agent_label(session, question.asker_id)
            about = ChainOfCommand(session).about(question)
            typer.echo(f"[question {question.id}] from {asker}, about {about}:\n{question.text}\n")
        for task in items.awaiting_signoff:
            typer.echo(f"[sign-off, task {task.id}] {task.title}: {task.pr_url}")
            typer.echo(f"    what to check: workforce report {task.id}")
            typer.echo(f"    approve: workforce approve {task.id}")
            typer.echo(f'    send back: workforce reject {task.id} "what to change"')
        for task in items.blocked:
            typer.echo(f"[blocked, task {task.id}] {task.title}: {task.blocked_reason}")
        for directive in items.failed_directives:
            typer.echo(f"[failed request {directive.id}] {directive.detail}")
        for brief in items.failed_briefs:
            typer.echo(f"[failed brief {brief.id}] {brief.detail}")
        for brief in items.plans_waiting:
            typer.echo(f"[plan for brief {brief.id} waits for your yes] {brief.detail}")
        for line in stuck:
            typer.echo(line)


def _github(settings: Settings) -> GitHubClient:
    http = httpx.Client(timeout=30)
    return GitHubClient(http, build_token_provider(settings, http), settings.github_api_url)


@app.command()
def approve(task_id: int) -> None:
    """Sign off a task: merge its pull request on GitHub and mark it done."""
    settings = get_settings()
    with session_scope(_engine(settings)) as session:
        task = OwnerDesk(session).approve(task_id, _github(settings))
        typer.echo(f"Merged and done: task {task.id}, {task.title}")


@app.command()
def reject(task_id: int, feedback: str) -> None:
    """Send a task awaiting sign-off back to its author with what to change."""
    with session_scope(_engine(get_settings())) as session:
        OwnerDesk(session).request_changes(task_id, feedback)
        typer.echo(f"Task {task_id} sent back with your feedback")


@app.command()
def fitness(
    agent: Annotated[str, typer.Option(help="Only this agent.")] = "",
    drill: Annotated[str, typer.Option(help="Only this drill (see --list).")] = "",
    list_drills: Annotated[bool, typer.Option("--list", help="Show the drills and stop.")] = False,
) -> None:
    """Put agents through their drills in a throwaway project and report how they did."""
    if list_drills:
        for name, library in (
            ("Captain", CAPTAIN),
            ("Team Lead", LEAD),
            ("QA", QA),
            ("Worker", WORKER),
        ):
            typer.echo(f"{name}:")
            for item in library:
                typer.echo(f"  {item.key:18} {item.title}. Guards against: {item.lesson}")
        with session_scope(_engine(get_settings())) as session:
            added = coach_drills(session)
        if added:
            typer.echo("Added by the Coach:")
        for row in added:
            typer.echo(
                f"  {row.key} ({row.target.value}) {row.title}. Guards against: {row.lesson}"
            )
        return
    engine = _engine(get_settings())
    outcomes = FitnessTest(engine, ClaudeAgentRunner()).run(agent or None, drill or None)
    if not outcomes:
        typer.echo("No drills matched.")
        raise typer.Exit(1)
    for outcome in outcomes:
        mark = "PASS" if outcome.passed else "FAIL"
        typer.echo(f"{mark}  {outcome.agent:28} {outcome.drill.title}  (${outcome.cost_usd:.3f})")
        if not outcome.passed:
            typer.echo(f"      {outcome.detail}")
    passed = sum(outcome.passed for outcome in outcomes)
    cost = sum(outcome.cost_usd for outcome in outcomes)
    typer.echo(f"\n{passed} of {len(outcomes)} drills passed. Cost: ${cost:.2f}")
    if passed < len(outcomes):
        raise typer.Exit(1)


@app.command()
def training() -> None:
    """Show recent incidents, the drills written for them and how retraining went."""
    with session_scope(_engine(get_settings())) as session:
        typer.echo(admin.training_report(session))


@app.command()
def standard(text: str) -> None:
    """Set a lasting rule for how agents work or write. Everyone it covers is retrained."""
    with session_scope(_engine(get_settings())) as session:
        filed = admin.set_standard(session, text)
        typer.echo(f"Standard {filed.id} passed to the Coach; see: workforce training")


@app.command()
def style(
    text: Annotated[str | None, typer.Argument(help='New style, or "reset".')] = None,
) -> None:
    """Show or change how agents write to you."""
    with session_scope(_engine(get_settings())) as session:
        if text is not None:
            set_owner_style(session, text)
        typer.echo(owner_style(session))


@app.command(name="machine")
def show_machine(
    share: Annotated[str | None, typer.Argument(help="New share, such as 80%.")] = None,
) -> None:
    """Show this machine and how much of it agents may use, or change that share."""
    with session_scope(_engine(get_settings())) as session:
        if share is not None:
            try:
                machine.set_share(session, share)
            except ValueError as exc:
                typer.echo(str(exc))
                raise typer.Exit(code=1) from exc
        typer.echo(
            machine.describe(machine.profile(), machine.share(session), machine.walls(session))
        )


@app.command(name="runs")
def show_runs() -> None:
    """What is running and waiting in the factory."""
    with session_scope(_engine(get_settings())) as session:
        typer.echo(runs.report(session))


@app.command()
def lessons() -> None:
    """List every rule that has been added to a role."""
    with session_scope(_engine(get_settings())) as session:
        typer.echo(admin.lessons_report(session))


@app.command(name="lesson-add")
def lesson_add(role: str, rule: str) -> None:
    """Add a rule to a role yourself."""
    with session_scope(_engine(get_settings())) as session:
        typer.echo(f"Added to {admin.add_owner_lesson(session, role, rule).name}")


@app.command(name="lesson-remove")
def lesson_remove(lesson_id: int) -> None:
    """Take a rule back out of a role."""
    with session_scope(_engine(get_settings())) as session:
        typer.echo(f"Removed: {admin.remove_lesson(session, lesson_id).text}")


@app.command()
def incident(
    agent: str,
    what: str,
    task: Annotated[int | None, typer.Option(help="The task it happened on.")] = None,
) -> None:
    """Report something an agent got wrong. The Coach turns it into a drill."""
    with session_scope(_engine(get_settings())) as session:
        filed = admin.report_incident(session, agent, what, task)
        typer.echo(f"Incident {filed.id} filed for {filed.agent_label}; the Coach has it")


@app.command()
def retrain(
    agent: str,
    drill: str,
    condition: Annotated[
        str, typer.Option(help="A rule to add to the agent's role before it retakes the drill.")
    ] = "",
) -> None:
    """Make an agent take a Coach drill again at its next free moment."""
    with session_scope(_engine(get_settings())) as session:
        admin.retrain(session, agent, drill, condition)
        typer.echo(f"{agent} will take {drill} at its next free moment")


@app.command(name="drill-remove")
def drill_remove(drill: str) -> None:
    """Take a drill the Coach wrote out of the fitness test."""
    with session_scope(_engine(get_settings())) as session:
        admin.remove_drill(session, drill)
        typer.echo(f"Removed {drill}")


@app.command()
def withdraw(request_id: int) -> None:
    """Take back a request to the Captain that has not become work yet."""
    with session_scope(_engine(get_settings())) as session:
        OwnerDesk(session).withdraw(request_id)
        typer.echo(f"Request {request_id} withdrawn")


@app.command()
def retry(task_id: int) -> None:
    """Send a blocked task back to the stage that failed (work, QA or Lead approval)."""
    with session_scope(_engine(get_settings())) as session:
        task = Board(session).retry(task_id, actor=OWNER)
        typer.echo(f"Task {task_id} is back in {task.status.value}")


@app.command()
def replan(
    plan_id: int,
    brief: Annotated[bool, typer.Option("--brief", help="It is a brief, not a request.")] = False,
) -> None:
    """Try again to plan a request (or brief) that failed. Answers already given are kept."""
    with session_scope(_engine(get_settings())) as session:
        OwnerDesk(session).replan(plan_id, brief=brief)
        typer.echo(f"{'Brief' if brief else 'Request'} {plan_id} will be planned again")


@app.command()
def cancel(task_id: int, reason: str = "") -> None:
    """Stop a task for good and close any questions still open about it."""
    with session_scope(_engine(get_settings())) as session:
        OwnerDesk(session).cancel(task_id, reason)
        typer.echo(f"Cancelled task {task_id}")


@app.command("log")
def show_log(
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Keep printing new runs.")] = False,
    limit: Annotated[int, typer.Option(help="How many past runs to show first.")] = 20,
) -> None:
    """Show what each agent was asked and what it replied, in order."""
    engine = _engine(get_settings())
    with session_scope(engine) as session:
        newest = session.exec(select(func.max(Transcript.id))).one() or 0
    last_seen = max(0, newest - limit)
    while True:
        with session_scope(engine) as session:
            query = select(Transcript).where(col(Transcript.id) > last_seen)
            for entry in session.exec(query.order_by(col(Transcript.id))):
                last_seen = pk(entry)
                typer.echo(_format_transcript(entry))
        if not follow:
            return
        time.sleep(2)


def _format_transcript(entry: Transcript) -> str:
    stamp = entry.created_at.strftime("%H:%M:%S")
    status = "" if entry.ok else " [FAILED]"
    rule = "=" * 78
    return (
        f"{rule}\n{stamp}  {entry.agent_label}  on {entry.about}{status}  "
        f"(${entry.cost_usd:.4f}, {entry.turns} turns)\n{rule}\n"
        f"--- was asked ---\n{entry.prompt}\n\n--- replied ---\n{entry.reply}\n"
    )


@app.command()
def memory(
    name: Annotated[str, typer.Argument(help="An agent or team name. Omit to list all.")] = "",
    team: Annotated[bool, typer.Option("--team", help="NAME is a team, not an agent.")] = False,
    clear: Annotated[bool, typer.Option("--clear", help="Empty it (archived first).")] = False,
) -> None:
    """Review what agents and teams remember, or clear a notes file."""
    store = MemoryStore(get_settings().memory_dir.resolve())
    group = "teams" if team else "agents"
    if not name:
        listing = store.files()
        for kind, slug, size in listing:
            typer.echo(f"{kind[:-1]:5}  {slug:24} {size} characters")
        if not listing:
            typer.echo("Nobody has noted anything yet.")
    elif clear:
        cleared = store.clear(group, name)
        typer.echo(
            f"Cleared {name} (a copy is in its archive)." if cleared else "Nothing to clear."
        )
    else:
        typer.echo(store.show(group, name) or "No notes.")


@app.command("retire-team")
def retire_team(
    name: str,
    restore: Annotated[bool, typer.Option("--restore", help="Bring it back instead.")] = False,
) -> None:
    """Retire a team you no longer need: no more work, gone from the office, history kept."""
    with session_scope(_engine(get_settings())) as session:
        try:
            if restore:
                typer.echo(f"{teams.restore(session, name).name} is back.")
                return
            team, cancelled = teams.retire(session, name)
        except BoardError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1) from exc
        typer.echo(f"Retired {team.name}. Unfinished tasks cancelled: {cancelled}.")


@app.command("add-task")
def add_task(
    team_id: int,
    title: str,
    description: str = "",
    assignee_id: Annotated[int | None, typer.Option(help="Assign and mark ready.")] = None,
) -> None:
    """Add a task to the board yourself. With --assignee-id it is picked up straight away."""
    with session_scope(_engine(get_settings())) as session:
        board = Board(session)
        task = board.create_task(
            team_id=team_id, title=title, description=description, created_by=OWNER
        )
        assert task.id is not None
        if assignee_id is not None:
            board.assign(task.id, assignee_id, actor=OWNER)
            board.transition(task.id, TaskStatus.READY, actor=OWNER)
        typer.echo(f"Created task {task.id} ({task.status.value})")


@app.command()
def discord() -> None:
    """Run the Discord bot: your messages in, notifications out."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    stop = _stop_on_signal()
    if not settings.discord_bot_token or not settings.discord_owner_user_id:
        logging.warning(
            "Discord is not configured. Set WORKFORCE_DISCORD_BOT_TOKEN and "
            "WORKFORCE_DISCORD_OWNER_USER_ID, then restart. Idle until then."
        )
        stop.wait()
        return
    engine = _engine(settings)
    client = DiscordClient(httpx.Client(timeout=30), settings.discord_bot_token)
    DiscordBot(engine, client, _github(settings), settings).run_forever(stop)


def _stop_on_signal() -> threading.Event:
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    return stop


@app.command()
def worker() -> None:
    """Run the dispatcher: starts agents when there is work, until interrupted."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    engine = _engine(settings)
    http = httpx.Client(timeout=30)
    tokens = build_token_provider(settings, http)
    sandbox_client = SandboxClient(http, settings.sandbox_url) if settings.sandbox_url else None
    fetcher = InstallerClient(http, settings.installer_url) if settings.installer_url else None
    staff = Staff(
        engine,
        Deps(
            runner=ClaudeAgentRunner(QueuedSandbox(engine) if sandbox_client else None, fetcher),
            ladder=True,
            ci_gate=settings.ci_gate,
            ci_look_seconds=settings.ci_look_seconds,
            ci_wait_minutes=settings.ci_wait_minutes,
            retries=settings.task_retries,
            model_ladder=tuple(settings.model_ladder),
            git=GitWorkspace(
                repos_dir=settings.repos_dir.resolve(),
                worktrees_dir=settings.worktrees_dir.resolve(),
                remote_base=settings.github_base_url,
            ),
            github=GitHubClient(http, tokens, settings.github_api_url),
            tokens=tokens,
            memory=MemoryStore(settings.memory_dir.resolve()),
            max_review_rounds=settings.max_review_rounds,
            deps_dir=settings.deps_dir.resolve() if sandbox_client else None,
            check_timeout_seconds=settings.check_timeout_seconds,
            installer=fetcher,
            runs_enabled=sandbox_client is not None,
            chat_model=settings.chat_model or None,
            owner_name=settings.owner_name,
            sandbox=QueuedSandbox(engine) if sandbox_client else None,
            package_facts=lambda kind, name, version: registry.describe(http, name, version, kind),
        ),
    )
    dispatcher = Dispatcher(
        engine,
        # Most urgent first: unblock people, finish work in flight, then start new work.
        [
            Answering(engine, staff),
            Packages(engine, staff),
            Review(engine, staff),
            Integration(engine, staff),
            # Retraining goes ahead of new work.
            Training(engine, staff, auto=settings.training_auto),
            Briefing(engine, staff),
            Designing(engine, staff, cap_usd=settings.architect_cap_usd),
            Morning(
                engine,
                staff,
                at=settings.brief_time,
                daily=settings.brief_daily,
                timezone=settings.timezone,
                briefs_dir=(settings.data_dir / "briefs").resolve(),
                monthly_cap_usd=settings.monthly_cap_usd,
            ),
            Planning(engine, staff),
            Execution(engine, staff),
            Binder(  # last: the binder waits for real work
                engine,
                staff,
                at=settings.binder_time,
                daily=settings.binder_daily,
                timezone=settings.timezone,
                out_dir=(settings.data_dir / "binder").resolve(),
                max_sections=settings.binder_max_sections,
            ),
        ],
        max_running=settings.max_running_agents,
        poll_interval=settings.poll_interval_seconds,
    )
    stop = _stop_on_signal()
    if sandbox_client is not None:
        # Everything agents run goes through one queue, sized to the machine's share.
        queue = RunQueue(engine, sandbox_client, staff.deps.git)
        threading.Thread(target=queue.run_forever, args=(stop,), name="run-queue").start()
    dispatcher.run_forever(stop)


manual_app = typer.Typer(no_args_is_help=True, help="The WorkForce binder.")
app.add_typer(manual_app, name="manual")
_REPO = Annotated[Path, typer.Option(help="The repository whose manual folder to use")]


@manual_app.command("check")
def manual_check(repo: _REPO = Path()) -> None:
    """Which sections break a rule, and which no longer match the code."""
    from workforce.manual.binder import check
    from workforce.manual.sections import SectionError

    broken = False
    try:
        reports = check(repo)
    except SectionError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    for report in reports:
        name = f"{report.section.number:02} {report.section.title}"
        state = "current" if report.fresh.current else "NEEDS REVISIT"
        typer.echo(f"{name}: {state}")
        for change in report.fresh.changes:
            typer.echo(f"    changed: {change}")
        for problem in report.problems:
            typer.echo(f"    rule: {problem}")
            broken = True
    if broken:
        raise typer.Exit(1)


@manual_app.command("build")
def manual_build(repo: _REPO = Path()) -> None:
    """Build manual/WorkForce Binder.pdf from the sections."""
    from workforce.manual.binder import OutOfBadgersError, build
    from workforce.manual.sections import SectionError

    try:
        typer.echo(f"Built {build(repo)}")
    except (SectionError, OutOfBadgersError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@manual_app.command("badgers")
def manual_badgers(repo: _REPO = Path()) -> None:
    """Write the twenty generated medallions into manual/badgers, keeping any there."""
    from workforce.manual.badgers import write_all

    written = write_all(repo / "manual" / "badgers")
    typer.echo(f"Wrote {len(written)} medallions")
