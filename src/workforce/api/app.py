"""HTTP API for the board. Bind it to localhost or a Tailscale address only."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.api.schemas import BoardView, TaskAssign, TaskCreate, TaskDetail, TaskTransition
from workforce.board.service import Board, BoardError, NotFoundError
from workforce.db import session_scope
from workforce.models import Agent, Project, Task, TaskStatus, Team

OWNER_ACTOR = "owner"


def create_app(engine: Engine) -> FastAPI:
    app = FastAPI(title="Work Force", version="0.1.0")

    def get_session() -> Iterator[Session]:
        with session_scope(engine) as session:
            yield session

    SessionDep = Annotated[Session, Depends(get_session)]  # noqa: N806

    @app.exception_handler(BoardError)
    def board_error(_request: Request, exc: BoardError) -> JSONResponse:
        status = 404 if isinstance(exc, NotFoundError) else 409
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/projects")
    def list_projects(session: SessionDep) -> list[Project]:
        return list(session.exec(select(Project).order_by(col(Project.id))))

    @app.get("/teams")
    def list_teams(session: SessionDep) -> list[Team]:
        return list(session.exec(select(Team).order_by(col(Team.id))))

    @app.get("/agents")
    def list_agents(session: SessionDep) -> list[Agent]:
        return list(session.exec(select(Agent).order_by(col(Agent.id))))

    @app.get("/projects/{project_id}/board")
    def board_view(project_id: int, session: SessionDep) -> BoardView:
        if session.get(Project, project_id) is None:
            raise HTTPException(status_code=404, detail=f"Project {project_id} does not exist")
        columns: dict[TaskStatus, list[Task]] = {status: [] for status in TaskStatus}
        for task in Board(session).list_tasks(project_id):
            columns[task.status].append(task)
        return BoardView(project_id=project_id, columns=columns)

    @app.post("/tasks", status_code=201)
    def create_task(body: TaskCreate, session: SessionDep) -> Task:
        return Board(session).create_task(
            team_id=body.team_id,
            title=body.title,
            description=body.description,
            created_by=OWNER_ACTOR,
        )

    @app.get("/tasks/{task_id}")
    def task_detail(task_id: int, session: SessionDep) -> TaskDetail:
        board = Board(session)
        return TaskDetail(task=board.get_task(task_id), events=board.events(task_id))

    @app.post("/tasks/{task_id}/assign")
    def assign_task(task_id: int, body: TaskAssign, session: SessionDep) -> Task:
        return Board(session).assign(task_id, body.agent_id, actor=OWNER_ACTOR)

    @app.post("/tasks/{task_id}/transition")
    def transition_task(task_id: int, body: TaskTransition, session: SessionDep) -> Task:
        return Board(session).transition(
            task_id, body.status, actor=OWNER_ACTOR, detail=body.detail
        )

    return app
