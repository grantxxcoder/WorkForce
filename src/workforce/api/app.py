"""HTTP API for the board. Bind it to localhost or a Tailscale address only."""

import hashlib
import hmac
from collections.abc import Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import engagement, machine, people, staffing, teams
from workforce import inbox as inbox_items
from workforce.agents.policy import SUPPORTED_TOOLS
from workforce.api.schemas import (
    AgentView,
    BoardView,
    BriefCreate,
    InboxView,
    Mistake,
    NewMember,
    NewPerson,
    QuestionView,
    Rank,
    Reason,
    RoleChange,
    RuleOfEngagement,
    TaskAssign,
    TaskCreate,
    TaskDetail,
    TaskTransition,
    TeamCopies,
    Text,
)
from workforce.board.service import Board, BoardError, NotFoundError
from workforce.chain import OWNER, ChainOfCommand
from workforce.db import session_scope
from workforce.github.client import GitHubClient
from workforce.labels import agent_label, shown_name
from workforce.models import (
    Agent,
    Brief,
    CoachDrill,
    Directive,
    DrillResult,
    Project,
    Question,
    Role,
    Task,
    TaskStatus,
    Team,
    Transcript,
    pk,
)
from workforce.office import agents_directory, office_state, set_mode, set_theme
from workforce.office_life import Weather, add_life
from workforce.owner import OwnerDesk
from workforce.packages import service as packages
from workforce.runs import service as runs
from workforce.training import admin as training

_OFFICE_STATIC = Path(__file__).resolve().parent.parent / "office_static"
PASSWORD_HEADER = "X-Office-Password"
_ADMIN = "/office/admin"
_OFFICE_PASSWORD = "That is the office password, which is the host's. Choose another."
_NO_PASSWORD = (
    "Changing things from the office needs a password. Add WORKFORCE_OFFICE_PASSWORD=... to "
    "workforce.env and run `docker compose up -d`."
)


def create_app(
    engine: Engine,
    *,
    monthly_cap_usd: float = 100.0,
    timezone: str = "Europe/London",
    weather: Weather | None = None,
    password: str = "",
    overlay: Path | None = None,
    github: Callable[[], GitHubClient] | None = None,
    max_running_agents: int = 5,
    models: Sequence[str] = (),
    owner_name: str = "",
) -> FastAPI:
    app = FastAPI(title="Work Force", version="0.1.0")
    saved = staffing.Overlay(overlay)
    known: dict[str, str] = {}  # a password's digest -> whose it is, once it has matched

    def someone_elses(supplied: str) -> str:
        """The name of the person, other than the host, this password belongs to; else ""."""
        if not supplied:
            return ""
        digest = hashlib.sha256(supplied.encode()).hexdigest()
        if digest not in known:
            with session_scope(engine) as session:
                person = people.signed_in(session, supplied)
                if person is None:
                    return ""
                known[digest] = person.name
        return known[digest]

    @app.middleware("http")
    async def lock(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """With a password set, nothing is changed without it. Without one, the office's
        own controls stay shut; how a room looks is the only thing anyone may change."""
        path = request.url.path
        looks = path == "/office/mode" or path.endswith("/theme")
        if request.method in ("GET", "HEAD", "OPTIONS") or looks:
            return await call_next(request)
        if not password:
            if path.startswith(_ADMIN):
                return JSONResponse(status_code=403, content={"detail": _NO_PASSWORD})
        else:
            supplied = request.headers.get(PASSWORD_HEADER, "")
            if not hmac.compare_digest(supplied.encode(), password.encode()):
                name = someone_elses(supplied)
                if not name:
                    return JSONResponse(status_code=401, content={"detail": "Wrong password."})
                # Signed in, but for now only the host changes things from the office.
                if path != _ADMIN + "/unlock":
                    detail = f"You are signed in as {name}. For now only the host can change that."
                    return JSONResponse(status_code=403, content={"detail": detail})
                request.state.person = name
        return await call_next(request)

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

    def question_view(session: Session, question: Question) -> QuestionView:
        return QuestionView(
            question=question,
            asker=agent_label(session, question.asker_id),
            recipient=agent_label(session, question.recipient_id),
            about=ChainOfCommand(session).about(question),
        )

    @app.get("/agents")
    def list_agents(session: SessionDep) -> list[AgentView]:
        agents = session.exec(select(Agent).order_by(col(Agent.id)))
        return [AgentView(agent=agent, label=agent_label(session, agent.id)) for agent in agents]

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
            created_by=OWNER,
        )

    @app.get("/tasks/{task_id}")
    def task_detail(task_id: int, session: SessionDep) -> TaskDetail:
        board = Board(session)
        task = board.get_task(task_id)
        assignee = agent_label(session, task.assignee_id) if task.assignee_id else None
        return TaskDetail(task=task, assignee=assignee, events=board.events(task_id))

    @app.post("/tasks/{task_id}/assign")
    def assign_task(task_id: int, body: TaskAssign, session: SessionDep) -> Task:
        return Board(session).assign(task_id, body.agent_id, actor=OWNER)

    @app.post("/tasks/{task_id}/transition")
    def transition_task(task_id: int, body: TaskTransition, session: SessionDep) -> Task:
        return Board(session).transition(task_id, body.status, actor=OWNER, detail=body.detail)

    @app.post("/directives", status_code=201)
    def create_directive(body: Text, session: SessionDep) -> Directive:
        """Ask the Captain for something."""
        return OwnerDesk(session).direct(body.text)

    @app.get("/directives")
    def list_directives(session: SessionDep) -> list[Directive]:
        return list(session.exec(select(Directive).order_by(col(Directive.id))))

    @app.post("/briefs", status_code=201)
    def create_brief(body: BriefCreate, session: SessionDep) -> Brief:
        """Hand work straight to a team's Lead."""
        return OwnerDesk(session).brief_team(body.team_id, body.text)

    @app.get("/briefs")
    def list_briefs(session: SessionDep) -> list[Brief]:
        return list(session.exec(select(Brief).order_by(col(Brief.id))))

    @app.get("/questions")
    def list_questions(session: SessionDep) -> list[QuestionView]:
        questions = session.exec(select(Question).order_by(col(Question.id)))
        return [question_view(session, question) for question in questions]

    @app.get("/inbox")
    def inbox(session: SessionDep) -> InboxView:
        """Everything waiting on the owner."""
        items = OwnerDesk(session).inbox()
        return InboxView(
            questions=[question_view(session, question) for question in items.questions],
            awaiting_signoff=items.awaiting_signoff,
            blocked=items.blocked,
            failed_directives=items.failed_directives,
            failed_briefs=items.failed_briefs,
        )

    @app.post("/questions/{question_id}/answer")
    def answer_question(question_id: int, body: Text, session: SessionDep) -> Question:
        return OwnerDesk(session).answer(question_id, body.text)

    @app.post("/tasks/{task_id}/request-changes")
    def request_changes(task_id: int, body: Text, session: SessionDep) -> Task:
        return OwnerDesk(session).request_changes(task_id, body.text)

    @app.post("/tasks/{task_id}/retry")
    def retry_task(task_id: int, session: SessionDep) -> Task:
        """Send a blocked task back to the stage that failed."""
        return Board(session).retry(task_id, actor=OWNER)

    @app.post("/tasks/{task_id}/cancel")
    def cancel_task(task_id: int, body: Reason, session: SessionDep) -> Task:
        return OwnerDesk(session).cancel(task_id, body.text)

    @app.get("/transcripts")
    def list_transcripts(
        session: SessionDep, after_id: int = 0, limit: int = 50
    ) -> list[Transcript]:
        """Every agent run in order: what it was asked and what it replied."""
        query = (
            select(Transcript)
            .where(col(Transcript.id) > after_id)
            .order_by(col(Transcript.id))
            .limit(min(limit, 200))
        )
        return list(session.exec(query))

    @app.get("/fitness")
    def fitness_results(session: SessionDep) -> list[DrillResult]:
        """Each agent's most recent result on each drill."""
        latest: dict[tuple[int, str], DrillResult] = {}
        for result in session.exec(select(DrillResult).order_by(col(DrillResult.id))):
            latest[(result.agent_id, result.drill)] = result
        return list(latest.values())

    @app.get("/office", include_in_schema=False)
    def office_page() -> FileResponse:
        """The 3D office view."""
        page = _OFFICE_STATIC / "index.html"
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/office/state")
    def office_view(session: SessionDep) -> dict[str, Any]:
        """Everything the office view draws: rooms, agents, what each is doing."""
        state = office_state(session, monthly_cap_usd=monthly_cap_usd)
        state["factory"] = runs.factory_state(session)
        return add_life(session, state, timezone=timezone, weather=weather)

    @app.get("/office/agents")
    def office_agents(session: SessionDep) -> dict[str, Any]:
        """Everyone in the office, for the Agents view: a tile's front and back."""
        return {"agents": agents_directory(session)}

    @app.get("/office/inbox")
    def office_inbox(session: SessionDep) -> dict[str, Any]:
        """Everything waiting on the owner in one list, and what he has decided."""
        return {
            "kinds": inbox_items.KINDS,
            "waiting": inbox_items.waiting(session),
            "history": inbox_items.decided(session),
        }

    @app.get("/office/graph")
    def office_graph(session: SessionDep) -> dict[str, Any]:
        """Everyone, the lines between them, the rule on each line and how busy it is."""
        return engagement.graph(session)

    @app.get("/office/help")
    def office_help() -> dict[str, Any]:
        """How to use WorkForce: every chat command, and every command for the terminal."""
        import typer.main

        from workforce.chat.commands import HELP
        from workforce.cli import app as cli  # imported here: the CLI itself imports this app

        group = typer.main.get_command(cli)
        terminal = [
            {"name": name, "does": command.get_short_help_str(limit=200)}
            for name, command in sorted(getattr(group, "commands", {}).items())
        ]
        return {"chat": HELP, "terminal": [entry for entry in terminal if entry["does"]]}

    @app.post("/office/teams/{team_id}/theme")
    def choose_theme(team_id: int, body: Text, session: SessionDep) -> Team:
        return set_theme(session, team_id, body.text)

    @app.post("/office/mode")
    def choose_mode(body: Text, session: SessionDep) -> dict[str, str]:
        """Switch the whole office between its looks."""
        return {"mode": set_mode(session, body.text)}

    # ---- the office's own controls: everything below needs the password ----------------
    @app.get(_ADMIN + "/options")
    def admin_options(session: SessionDep) -> dict[str, Any]:
        """What the office's controls can choose from."""
        role_by_id = {r.id: r for r in session.exec(select(Role))}
        members: dict[int | None, list[dict[str, Any]]] = {}
        for agent in session.exec(select(Agent).order_by(col(Agent.id))):
            role = role_by_id[agent.role_id]
            members.setdefault(agent.team_id, []).append(
                {
                    "id": agent.id,
                    "name": agent.name,
                    "shown": shown_name(agent, role),
                    "role": role.name,
                    "kind": agent.kind.value,
                    "reviews": role.can_review,
                }
            )
        return {
            "password_set": bool(password),
            "share": round(machine.share(session) * 100),
            "tools": sorted(SUPPORTED_TOOLS),
            "max_copies": staffing.MAX_COPIES,
            "models": list(models),
            "projects": [
                {"id": p.id, "name": p.name}
                for p in session.exec(select(Project).order_by(col(Project.id)))
            ],
            "teams": [
                {
                    "id": t.id,
                    "name": t.name,
                    "retired": t.retired,
                    "paused": t.paused,
                    "project_id": t.project_id,
                    "members": len(members.get(t.id, [])),
                    "people": members.get(t.id, []),
                }
                for t in session.exec(select(Team).order_by(col(Team.id)))
            ],
            "roles": [
                {
                    "id": r.id,
                    "name": r.name,
                    "write_scope": r.write_scope,
                    "allowed_tools": r.allowed_tools,
                    "model": r.model,
                    "hireable": r.id not in staffing.held_by_named(session),
                }
                for r in session.exec(select(Role).order_by(col(Role.name)))
            ],
        }

    @app.post(_ADMIN + "/unlock")
    def unlock(request: Request, session: SessionDep) -> dict[str, Any]:
        """Reaching this at all means the password was right. Says whose it was."""
        name = getattr(request.state, "person", "")
        return {
            "ok": True,
            "person": name or people.host(session, owner_name).name,
            "host": not name,
        }

    @app.get("/office/people")
    def office_people(session: SessionDep) -> dict[str, Any]:
        """Everyone with agents in this office, and how much of it is theirs."""
        people.host(session, owner_name)
        return {"people": people.listing(session)}

    @app.post(_ADMIN + "/people", status_code=201)
    def add_person(body: NewPerson, session: SessionDep) -> dict[str, Any]:
        if password and hmac.compare_digest(body.password.encode(), password.encode()):
            raise HTTPException(
                status_code=409, detail="That is the office password. Choose another."
            )
        people.host(session, owner_name)
        person = people.add(session, body.name, body.password, body.rank)
        return {"id": person.id, "name": person.name}

    @app.post(_ADMIN + "/people/{person_id}/password")
    def person_password(person_id: int, body: Text, session: SessionDep) -> dict[str, str]:
        if password and hmac.compare_digest(body.text.encode(), password.encode()):
            raise HTTPException(
                status_code=409, detail="That is the office password. Choose another."
            )
        known.clear()
        return {"name": people.set_password(session, person_id, body.text).name}

    @app.post(_ADMIN + "/people/{person_id}/rank")
    def person_rank(person_id: int, body: Rank, session: SessionDep) -> dict[str, Any]:
        person = people.set_rank(session, person_id, body.rank)
        return {"name": person.name, "rank": person.rank}

    @app.post(_ADMIN + "/people/{person_id}/remove")
    def remove_person(person_id: int, session: SessionDep) -> dict[str, str]:
        known.clear()
        return {"name": people.remove(session, person_id).name}

    @app.post(_ADMIN + "/teams/copy", status_code=201)
    def copy_team(body: TeamCopies, session: SessionDep) -> dict[str, Any]:
        made = staffing.copy_team(
            session, saved, template_id=body.template_id, count=body.count,
            project_id=body.project_id, name=body.name,
        )  # fmt: skip
        return {
            "teams": [team.name for team in made],
            "note": staffing.crowding_note(session, max_running_agents),
        }

    def team_or_404(session: Session, team_id: int) -> Team:
        team = session.get(Team, team_id)
        if team is None:
            raise HTTPException(status_code=404, detail=f"Team {team_id} does not exist")
        return team

    @app.post(_ADMIN + "/teams/{team_id}/retire")
    def retire_team(team_id: int, session: SessionDep) -> dict[str, Any]:
        team, cancelled = teams.retire(session, team_or_404(session, team_id).name)
        staffing.remember_retired(saved, team)
        return {"team": team.name, "cancelled": cancelled}

    @app.post(_ADMIN + "/teams/{team_id}/restore")
    def restore_team(team_id: int, session: SessionDep) -> dict[str, Any]:
        team = teams.restore(session, team_or_404(session, team_id).name)
        staffing.remember_retired(saved, team)
        return {"team": team.name}

    @app.post(_ADMIN + "/teams/{team_id}/rename")
    def rename_team(team_id: int, body: Text, session: SessionDep) -> dict[str, str]:
        team = staffing.rename_team(session, saved, team_id=team_id, name=body.text)
        return {"team": team.name}

    @app.post(_ADMIN + "/teams/{team_id}/members", status_code=201)
    def add_member(team_id: int, body: NewMember, session: SessionDep) -> dict[str, str]:
        agent = staffing.add_member(
            session, saved, team_id=team_id, name=body.name, role_id=body.role_id
        )
        role = session.get_one(Role, agent.role_id)
        return {
            "name": agent.name,
            "shown": shown_name(agent, role),
            "role": role.name,
            "team": team_or_404(session, team_id).name,
        }

    @app.post(_ADMIN + "/agents/{agent_id}/remove")
    def remove_member(agent_id: int, session: SessionDep) -> dict[str, str]:
        agent = staffing.remove_member(session, saved, agent_id=agent_id)
        return {"removed": agent.name}

    @app.post(_ADMIN + "/teams/{team_id}/{state}")
    def pause_team(team_id: int, state: str, session: SessionDep) -> dict[str, Any]:
        if state not in ("pause", "resume"):
            raise HTTPException(status_code=404, detail="Not found")
        team = team_or_404(session, team_id)
        team.paused = state == "pause"
        session.add(team)
        return {"team": team.name, "paused": team.paused}

    @app.post(_ADMIN + "/roles/{role_id}")
    def change_role(role_id: int, body: RoleChange, session: SessionDep) -> Role:
        return staffing.change_role(
            session, saved, role_id=role_id, write_scope=body.write_scope,
            allowed_tools=body.allowed_tools,
        )  # fmt: skip

    @app.post(_ADMIN + "/agents/{agent_id}/model")
    def set_agent_model(agent_id: int, body: Reason, session: SessionDep) -> dict[str, Any]:
        """An empty text puts the agent back on its role's model."""
        agent = staffing.set_agent_model(
            session, saved, agent_id=agent_id, model=body.text, offered=list(models)
        )
        role = session.get_one(Role, agent.role_id)
        return {"who": agent_label(session, agent_id), "model": agent.model_under(role)}

    @app.post(_ADMIN + "/machine")
    def set_machine_share(body: Text, session: SessionDep) -> dict[str, float]:
        try:
            part = machine.set_share(session, body.text)
            allowed = machine.allowed(session)
            return {
                "share": round(part * 100),
                "cores": allowed.cores,
                "memory_gb": allowed.memory_gb,
            }
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post(_ADMIN + "/runs/{run_id}/{what}")
    def change_run(run_id: int, what: str, session: SessionDep) -> dict[str, Any]:
        if what not in ("cancel", "first"):
            raise HTTPException(status_code=404, detail="Not found")
        try:
            job = (runs.cancel if what == "cancel" else runs.move_first)(session, run_id)
        except runs.RunError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"run": job.id, "status": job.status.value}

    @app.get(_ADMIN + "/training")
    def training_overview(session: SessionDep) -> dict[str, Any]:
        return training.overview(session)

    @app.post(_ADMIN + "/training/incident", status_code=201)
    def report_mistake(body: Mistake, session: SessionDep) -> dict[str, int | None]:
        return {"incident": training.report_incident(session, body.role, body.text).id}

    @app.post(_ADMIN + "/training/standard", status_code=201)
    def set_standard(body: Text, session: SessionDep) -> dict[str, int | None]:
        return {"standard": training.set_standard(session, body.text).id}

    @app.post(_ADMIN + "/training/retrain/{retraining_id}")
    def retrain(retraining_id: int, body: Reason, session: SessionDep) -> dict[str, str]:
        owed = training.retrain_failed(session, retraining_id, body.text)
        return {"who": agent_label(session, owed.agent_id)}

    @app.post(_ADMIN + "/training/drills/{drill_id}/remove")
    def remove_drill(drill_id: int, session: SessionDep) -> dict[str, str]:
        drill = session.get(CoachDrill, drill_id)
        if drill is None:
            raise HTTPException(status_code=404, detail=f"Drill {drill_id} does not exist")
        return {"drill": training.remove_drill(session, drill.key).title}

    @app.post(_ADMIN + "/training/lessons/{lesson_id}/remove")
    def remove_lesson(lesson_id: int, session: SessionDep) -> dict[str, str]:
        return {"lesson": training.remove_lesson(session, lesson_id).text}

    @app.post(_ADMIN + "/graph/rules")
    def set_rule(body: RuleOfEngagement, session: SessionDep) -> dict[str, Any]:
        rule = engagement.set_rule(
            session,
            body.source,
            body.target,
            guidance=body.guidance,
            check_first=body.check_first,
            per_day=body.per_day,
        )
        return {"id": rule.id}

    @app.post(_ADMIN + "/graph/rules/{rule_id}/remove")
    def remove_rule(rule_id: int, session: SessionDep) -> dict[str, int]:
        return {"id": pk(engagement.remove_rule(session, rule_id))}

    @app.post(_ADMIN + "/requests/{request_id}/{what}")
    def settle_request(request_id: int, what: str, session: SessionDep) -> dict[str, int]:
        """Have a request that could not be planned tried again, or take it back."""
        if what not in ("replan", "withdraw"):
            raise HTTPException(status_code=404, detail="replan or withdraw")
        desk = OwnerDesk(session)
        row = desk.replan(request_id) if what == "replan" else desk.withdraw(request_id)
        return {"request": pk(row)}

    @app.post(_ADMIN + "/briefs/{brief_id}/replan")
    def replan_brief(brief_id: int, session: SessionDep) -> dict[str, int]:
        return {"brief": pk(OwnerDesk(session).replan(brief_id, brief=True))}

    @app.post(_ADMIN + "/packages/{package_id}/{what}")
    def decide_package(
        package_id: int, what: str, body: Reason, session: SessionDep
    ) -> dict[str, str]:
        """The owner's own yes or no to a package an agent asked for."""
        if what not in ("approve", "reject"):
            raise HTTPException(status_code=404, detail="approve or reject")
        request = packages.get(session, package_id)
        note = body.text.strip()
        if what == "approve":
            packages.approve(session, request, decided_by=OWNER, note=note)
        elif not note:
            raise HTTPException(
                status_code=422, detail="Say why, or what to use instead: the agent is told."
            )
        else:
            packages.reject(session, request, decided_by=OWNER, note=note)
        return {"package": packages.spec(request)}

    @app.post(_ADMIN + "/tasks/{task_id}/approve")
    def approve_task(task_id: int, session: SessionDep) -> Task:
        if github is None:
            raise HTTPException(status_code=409, detail="GitHub is not set up on this server")
        return OwnerDesk(session).approve(task_id, github())

    app.mount("/office/static", _FreshStatic(directory=_OFFICE_STATIC), name="office-static")
    return app


class _FreshStatic(StaticFiles):
    """The office's own files, always checked for a newer version before being reused.

    Without this a browser keeps old scripts after an update, and the office looks unchanged.
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response
