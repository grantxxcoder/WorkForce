"""Command line entry point: ``workforce --help``."""

import logging
import signal
import threading
from pathlib import Path
from typing import Annotated

import httpx
import typer
import uvicorn
from sqlalchemy import Engine

from workforce.agents.runner import ClaudeAgentRunner
from workforce.api.app import OWNER_ACTOR, create_app
from workforce.board.service import Board
from workforce.config import Settings, get_settings
from workforce.db import init_db, make_engine, session_scope
from workforce.dispatcher import Dispatcher
from workforce.github.auth import build_token_provider
from workforce.github.client import GitHubClient
from workforce.models import TaskStatus
from workforce.seed import seed_from_file
from workforce.worker import TaskWorker, WorkerDeps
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
    with session_scope(_engine(get_settings())) as session:
        seed_from_file(session, path)
    typer.echo(f"Seeded from {path}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the board API."""
    uvicorn.run(create_app(_engine(get_settings())), host=host, port=port)


@app.command("add-task")
def add_task(
    team_id: int,
    title: str,
    description: str = "",
    assignee_id: Annotated[int | None, typer.Option(help="Assign and mark ready.")] = None,
) -> None:
    """Add a task to the board. With --assignee-id it is picked up straight away."""
    with session_scope(_engine(get_settings())) as session:
        board = Board(session)
        task = board.create_task(
            team_id=team_id, title=title, description=description, created_by=OWNER_ACTOR
        )
        assert task.id is not None
        if assignee_id is not None:
            board.assign(task.id, assignee_id, actor=OWNER_ACTOR)
            board.transition(task.id, TaskStatus.READY, actor=OWNER_ACTOR)
        typer.echo(f"Created task {task.id} ({task.status.value})")


@app.command()
def worker() -> None:
    """Run the dispatcher: starts agents on ready tasks until interrupted."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    engine = _engine(settings)
    http = httpx.Client(timeout=30)
    tokens = build_token_provider(settings, http)
    deps = WorkerDeps(
        runner=ClaudeAgentRunner(),
        git=GitWorkspace(
            repos_dir=settings.repos_dir.resolve(),
            worktrees_dir=settings.worktrees_dir.resolve(),
            remote_base=settings.github_base_url,
        ),
        github=GitHubClient(http, tokens, settings.github_api_url),
        tokens=tokens,
    )
    dispatcher = Dispatcher(
        engine,
        TaskWorker(engine, deps),
        max_running=settings.max_running_agents,
        poll_interval=settings.poll_interval_seconds,
    )
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    dispatcher.run_forever(stop)
