"""HTTP API for the board. Bind it to localhost or a Tailscale address only."""

import hashlib
import hmac
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import (
    asking,
    deletion,
    engagement,
    flow,
    handoffs,
    intake,
    looks,
    machine,
    people,
    scorecard,
    staffing,
    stop,
    teams,
    workspaces,
)
from workforce import inbox as inbox_items
from workforce.agents.policy import SUPPORTED_TOOLS
from workforce.api.schemas import (
    AgentView,
    BoardView,
    BriefCreate,
    FlowPath,
    HandoffChange,
    InboxView,
    IntakeChange,
    Joining,
    JoiningCheck,
    Mistake,
    NewMember,
    NewPerson,
    NewWorkspace,
    PlanAnswer,
    QuestionView,
    Rank,
    Reason,
    RoleChange,
    RoleLook,
    RuleOfEngagement,
    Size,
    TaskAssign,
    TaskCreate,
    TaskDetail,
    TaskTransition,
    TeamCopies,
    Text,
    WorkspaceSettings,
)
from workforce.board.service import Board, BoardError, NotFoundError
from workforce.chain import OWNER, ChainOfCommand
from workforce.db import session_scope
from workforce.github.client import GitHubClient
from workforce.labels import agent_label, shown_name
from workforce.memory import MemoryStore
from workforce.models import (
    Agent,
    AgentKind,
    Brief,
    CoachDrill,
    Directive,
    DrillResult,
    Person,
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
# Which of the host's workspaces a request is for. Honoured only with the host's password.
WORKSPACE_HEADER = "X-Office-Workspace"
_ADMIN = "/office/admin"
# What someone other than the host may do once signed in: ask, answer and settle their
# own work, and set up their own agents. Each of these checks that the thing is theirs.
_THEIR_OWN = re.compile(
    r"/directives|/briefs|/questions/\d+/answer|/tasks/\d+/(request-changes|retry|cancel)"
    r"|/office/join(/check)?"
    r"|/office/admin/(unlock|tasks/\d+/approve|requests/\d+/(replan|withdraw)"
    r"|briefs/\d+/(replan|plan-ok|plan-redo)|packages/\d+/(approve|reject))"
)


def _same_workspace(wanted: str | None, me: int | None) -> None:
    """A workspace's default is changed only in the workspace it was read from: a draft
    made in one is never saved into another the office switched to meanwhile."""
    if wanted is not None and wanted != ("" if me is None else str(me)):
        raise BoardError(
            "You switched workspace after opening this, so nothing was saved. It has been "
            "loaded again for the workspace you are in now."
        )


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
    memory: MemoryStore | None = None,
) -> FastAPI:
    app = FastAPI(title="Work Force", version="0.1.0")
    saved = staffing.Overlay(overlay)
    # A password's digest -> whose it is (name, id), once it has matched.
    known: dict[str, tuple[str, int]] = {}

    def someone_elses(supplied: str) -> tuple[str, int] | None:
        """The person, other than the host, this password belongs to, if anyone."""
        if not supplied or (password and hmac.compare_digest(supplied.encode(), password.encode())):
            return None
        digest = hashlib.sha256(supplied.encode()).hexdigest()
        if digest not in known:
            with session_scope(engine) as session:
                person = people.signed_in(session, supplied)
                if person is None:
                    return None
                known[digest] = (person.name, pk(person))
        return known[digest]

    def who(request: Request) -> int | None:
        """Whose desk a request is for: the signed-in person's, or the host's (None). The
        host may name one of his workspaces, and then it is that workspace's."""
        supplied = request.headers.get(PASSWORD_HEADER, "")
        found = someone_elses(supplied)
        if found:
            return found[1]
        wanted = request.headers.get(WORKSPACE_HEADER, "").strip()
        if not wanted.isdigit():
            return None
        # Only the host switches workspace to change things. Looking is open to anyone
        # who can open the office at all, as every other view is.
        looking = request.method in ("GET", "HEAD")
        if (
            password
            and not looking
            and not hmac.compare_digest(supplied.encode(), password.encode())
        ):
            return None
        with session_scope(engine) as session:
            chosen = session.get(Person, int(wanted))
            return pk(chosen) if chosen is not None and chosen.workspace else None

    Who = Annotated[int | None, Depends(who)]  # noqa: N806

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
                found = someone_elses(supplied)
                if found is None:
                    return JSONResponse(status_code=401, content={"detail": "Wrong password."})
                # Signed in as someone else: their own work is theirs to run; the office
                # itself (teams, roles, people, the machine) is the host's.
                if not _THEIR_OWN.fullmatch(path):
                    detail = f"You are signed in as {found[0]}. Only the host can change that."
                    return JSONResponse(status_code=403, content={"detail": detail})
                request.state.person = found[0]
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
    def create_directive(body: Text, session: SessionDep, me: Who) -> Directive:
        """Ask your Captain for something."""
        return OwnerDesk(session, me).direct(body.text)

    @app.get("/directives")
    def list_directives(session: SessionDep) -> list[Directive]:
        return list(session.exec(select(Directive).order_by(col(Directive.id))))

    @app.post("/briefs", status_code=201)
    def create_brief(body: BriefCreate, session: SessionDep, me: Who) -> Brief:
        """Hand work straight to the Lead of one of your teams."""
        return OwnerDesk(session, me).brief_team(body.team_id, body.text)

    @app.get("/briefs")
    def list_briefs(session: SessionDep) -> list[Brief]:
        return list(session.exec(select(Brief).order_by(col(Brief.id))))

    @app.get("/questions")
    def list_questions(session: SessionDep) -> list[QuestionView]:
        questions = session.exec(select(Question).order_by(col(Question.id)))
        return [question_view(session, question) for question in questions]

    @app.get("/inbox")
    def inbox(session: SessionDep, me: Who) -> InboxView:
        """Everything waiting on whoever is asking."""
        items = OwnerDesk(session, me).inbox()
        return InboxView(
            questions=[question_view(session, question) for question in items.questions],
            awaiting_signoff=items.awaiting_signoff,
            blocked=items.blocked,
            failed_directives=items.failed_directives,
            failed_briefs=items.failed_briefs,
        )

    @app.post("/questions/{question_id}/answer")
    def answer_question(question_id: int, body: Text, session: SessionDep, me: Who) -> Question:
        return OwnerDesk(session, me).answer(question_id, body.text)

    @app.post("/tasks/{task_id}/request-changes")
    def request_changes(task_id: int, body: Text, session: SessionDep, me: Who) -> Task:
        return OwnerDesk(session, me).request_changes(task_id, body.text)

    @app.post("/tasks/{task_id}/retry")
    def retry_task(task_id: int, session: SessionDep, me: Who) -> Task:
        """Send a blocked task back to the stage that failed."""
        board = Board(session)
        if not people.owns_team(session, me, board.get_task(task_id).team_id):
            raise BoardError(f"Task {task_id} is not yours")
        return board.retry(task_id, actor=OWNER)

    @app.post("/tasks/{task_id}/cancel")
    def cancel_task(task_id: int, body: Reason, session: SessionDep, me: Who) -> Task:
        return OwnerDesk(session, me).cancel(task_id, body.text)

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
    def office_view(session: SessionDep, me: Who) -> dict[str, Any]:
        """Everything the office view draws: rooms, agents, what each is doing. The
        header's counts and spending are the workspace's being looked at."""
        state = office_state(session, monthly_cap_usd=monthly_cap_usd, person_id=me)
        state["factory"] = runs.factory_state(session)
        return add_life(session, state, timezone=timezone, weather=weather)

    @app.get("/office/agents")
    def office_agents(session: SessionDep) -> dict[str, Any]:
        """Everyone in the office, for the Agents view: a tile's front and back."""
        return {"agents": agents_directory(session)}

    @app.get("/office/inbox")
    def office_inbox(session: SessionDep, me: Who) -> dict[str, Any]:
        """Everything waiting on whoever is asking in one list, and what they have decided."""
        return {
            "kinds": inbox_items.KINDS,
            "waiting": inbox_items.waiting(session, me),
            "history": inbox_items.decided(session, person_id=me),
        }

    # ---- workspaces: the host's separate set-ups, each on its own Claude key -------------
    @app.get("/office/workspaces")
    def office_workspaces(session: SessionDep) -> dict[str, Any]:
        """Each workspace, its key's name (never the key), caps and spending."""
        return {"workspaces": workspaces.listing(session), "key_prefix": workspaces.KEY_PREFIX}

    @app.post(_ADMIN + "/stop")
    def stop_everything(body: Reason, session: SessionDep) -> dict[str, Any]:
        """The kill switch: nothing new starts in any workspace until it is turned off."""
        return {"stopped": stop.stop(session, by="the office", why=body.text)}

    @app.post(_ADMIN + "/go")
    def start_again(session: SessionDep) -> dict[str, bool]:
        return {"was_stopped": stop.go(session)}

    @app.post(_ADMIN + "/workspaces", status_code=201)
    def create_workspace(body: NewWorkspace, session: SessionDep) -> dict[str, Any]:
        person, captain, team = workspaces.create(
            session, saved, name=body.name, credential=body.credential,
            monthly_cap_usd=body.monthly_cap_usd, daily_cap_usd=body.daily_cap_usd,
            discord_channel=_channel(body.discord_channel), captain_name=body.captain_name,
            personality=body.personality, team_name=body.team_name,
            template_id=body.template_id, project_id=body.project_id,
        )  # fmt: skip
        return {
            "id": person.id,
            "name": person.name,
            "captain": captain.name,
            "team": team.name if team else None,
            "key_present": workspaces.key_present(person),
        }

    @app.post(_ADMIN + "/workspaces/{workspace_id}/settings")
    def workspace_settings(
        workspace_id: int, body: WorkspaceSettings, session: SessionDep
    ) -> dict[str, Any]:
        """0 is the main workspace."""
        if body.name is not None:
            workspaces.rename(session, saved, workspace_id or None, body.name)
        person = workspaces.update(
            session, workspace_id or None, credential=body.credential,
            monthly_cap_usd=body.monthly_cap_usd, daily_cap_usd=body.daily_cap_usd,
            discord_channel=None if body.discord_channel is None
            else _channel(body.discord_channel),
        )  # fmt: skip
        return {"name": workspaces.shown_name(session, person)}

    @app.get("/office/scorecard")
    def office_scorecard(session: SessionDep, me: Who, weeks: int = 8) -> dict[str, Any]:
        """The three numbers, week by week, for whoever is asking. Worked out by code."""
        return scorecard.scorecard(session, person_id=me, weeks=weeks, timezone=timezone)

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
    def choose_mode(body: Text, session: SessionDep, me: Who) -> dict[str, str]:
        """Switch a workspace's office between its looks."""
        return {"mode": set_mode(session, body.text, me)}

    @app.post(_ADMIN + "/looks")
    def change_look(body: RoleLook, session: SessionDep, me: Who) -> dict[str, Any]:
        """How everyone with a role looks, in the workspace being changed."""
        return {"role": body.role, "look": looks.set_look(session, me, body.role, body.look)}

    # ---- the office's own controls: everything below needs the password ----------------
    @app.get(_ADMIN + "/options")
    def admin_options(session: SessionDep) -> dict[str, Any]:
        """What the office's controls can choose from."""
        role_by_id = {r.id: r for r in session.exec(select(Role))}
        workspace_ids = {p.id for p in workspaces.everyone(session) if p.workspace}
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
            "max_team_size": staffing.MAX_TEAM_SIZE,
            "workspaces": len(workspaces.everyone(session)),
            "former": [
                {"id": agent.id, "name": agent.name, "role": role_by_id[agent.role_id].name}
                for agent in deletion.former_agents(session)
            ],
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
                    "max_agents": t.max_agents,
                    "workspace": workspaces.describe(session, t.person_id)["name"]
                    if t.person_id is None or t.person_id in workspace_ids
                    else None,
                    # For switching to the team's workspace: "" is the main one.
                    "workspace_id": ""
                    if t.person_id is None
                    else str(t.person_id)
                    if t.person_id in workspace_ids
                    else None,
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
                    "agents": len(
                        session.exec(select(Agent.id).where(Agent.role_id == r.id)).all()
                    ),
                    "undeletable": deletion.role_blockers(session, pk(r)),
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
    def copy_team(body: TeamCopies, session: SessionDep, me: Who) -> dict[str, Any]:
        """New teams go into the workspace the host is in."""
        made = staffing.copy_team(
            session, saved, template_id=body.template_id, count=body.count,
            project_id=body.project_id, name=body.name,
            person=session.get(Person, me) if me is not None else None,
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

    @app.post(_ADMIN + "/roles/{role_id}/delete")
    def delete_role(role_id: int, session: SessionDep) -> dict[str, Any]:
        """A role, gone for good with everyone who has it and all they did."""
        name, agents = deletion.delete_role(session, saved, role_id, memory)
        return {"role": name, "agents": agents}

    @app.post(_ADMIN + "/teams/{team_id}/delete")
    def delete_team(team_id: int, session: SessionDep) -> dict[str, Any]:
        """A retired team, gone for good with everything it did."""
        name, agents = deletion.delete_team(session, saved, team_id, memory)
        return {"team": name, "agents": agents}

    # ---- flows: how a task travels through a team -----------------------------------
    @app.get("/office/flows")
    def flows(session: SessionDep, me: Who) -> dict[str, Any]:
        """The workspace's path and each of its teams', with what the editor offers."""
        found = [team for team in teams.active_teams(session) if team.person_id == me]
        return {
            "workspace": workspaces.describe(session, me)["name"],
            "default": flow.workspace_path(session, me),
            "teams": [flow.describe(session, team) for team in found],
            "core": flow.CORE,
            "kinds": flow.KINDS,
            "conditions": flow.CONDITIONS,
            "roles": sorted(role.name for role in session.exec(select(Role))),
            "max_steps": flow.MAX_STEPS,
        }

    @app.get("/office/intake")
    def intakes(session: SessionDep, me: Who) -> dict[str, Any]:
        """How requests come in to this workspace and each of its teams."""
        found = [team for team in teams.active_teams(session) if team.person_id == me]
        to = intake.receiver(session, me)
        return {
            "workspace": workspaces.describe(session, me)["name"],
            "receiver": to,
            "default": intake.workspace_path(session, me),
            "teams": [intake.describe(session, team) for team in found],
            "core": intake.CORE,
            "kinds": intake.KINDS,
            "conditions": intake.CONDITIONS,
            "assign": intake.ASSIGN_HOW,
            "roles": sorted(role.name for role in session.exec(select(Role))),
            "max_advisers": intake.MAX_ADVISERS,
        }

    @app.post(_ADMIN + "/intake/default")
    def set_default_intake(body: IntakeChange, session: SessionDep, me: Who) -> dict[str, Any]:
        """The default way requests come in, and who receives them (Captain or a team)."""
        _same_workspace(body.for_workspace, me)
        stored = intake.set_workspace(session, me, path=body.path, to=body.receiver)
        staffing.remember_setting(saved, session, "intake", me, json.dumps(stored))
        return stored

    @app.post(_ADMIN + "/teams/{team_id}/intake")
    def set_team_intake(team_id: int, body: FlowPath, session: SessionDep) -> dict[str, Any]:
        team = intake.set_team_path(session, pk(team_or_404(session, team_id)), body.path)
        staffing.remember_team_setting(saved, team, "intake")
        return intake.describe(session, team)

    @app.get("/office/asking")
    def askings(session: SessionDep, me: Who) -> dict[str, Any]:
        """How a question travels in this workspace and each of its teams."""
        found = [team for team in teams.active_teams(session) if team.person_id == me]
        return {
            "workspace": workspaces.describe(session, me)["name"],
            "default": asking.workspace_path(session, me),
            "teams": [asking.describe(session, team) for team in found],
            "core": asking.CORE,
            "kinds": asking.KINDS,
            "questions": asking.QUESTION_KINDS,
            "reach": asking.REACH,
            "roles": sorted(role.name for role in session.exec(select(Role))),
            "max_extra": asking.MAX_EXTRA,
        }

    @app.post(_ADMIN + "/asking/default")
    def set_default_asking(body: FlowPath, session: SessionDep, me: Who) -> dict[str, Any]:
        _same_workspace(body.for_workspace, me)
        path = asking.set_workspace_path(session, me, body.path or [])
        staffing.remember_setting(saved, session, "asking", me, json.dumps(path))
        return {"path": path}

    @app.post(_ADMIN + "/teams/{team_id}/asking")
    def set_team_asking(team_id: int, body: FlowPath, session: SessionDep) -> dict[str, Any]:
        team = asking.set_team_path(session, pk(team_or_404(session, team_id)), body.path)
        staffing.remember_team_setting(saved, team, "asking")
        return asking.describe(session, team)

    @app.get("/office/handoffs")
    def handoff_lists(session: SessionDep, me: Who) -> dict[str, Any]:
        """Who hands work to whom in this workspace and each of its teams."""
        found = [team for team in teams.active_teams(session) if team.person_id == me]
        workers = session.exec(
            select(Role.name).join(Agent, col(Agent.role_id) == col(Role.id))
            .where(Agent.kind == AgentKind.WORKER, col(Role.can_review).is_(False))
        ).all()  # fmt: skip
        return {
            "workspace": workspaces.describe(session, me)["name"],
            **handoffs.workspace_lists(session, me),
            "teams": [handoffs.describe(session, team) for team in found],
            "roles": sorted(set(workers)),
        }

    @app.post(_ADMIN + "/handoffs/default")
    def set_default_handoffs(body: HandoffChange, session: SessionDep, me: Who) -> dict[str, Any]:
        _same_workspace(body.for_workspace, me)
        lists = handoffs.set_workspace(
            session, me, captain_briefs=body.captain_briefs, lead_gives_to=body.lead_gives_to
        )
        staffing.remember_setting(saved, session, "handoffs", me, json.dumps(lists))
        return lists

    @app.post(_ADMIN + "/teams/{team_id}/handoffs")
    def set_team_handoffs(team_id: int, body: HandoffChange, session: SessionDep) -> dict[str, Any]:
        team = handoffs.set_team(session, pk(team_or_404(session, team_id)), body.lead_gives_to)
        staffing.remember_team_setting(saved, team, "handoffs")
        return handoffs.describe(session, team)

    @app.get("/office/teams/{team_id}/flow")
    def team_flow(team_id: int, session: SessionDep) -> dict[str, Any]:
        return flow.describe(session, team_or_404(session, team_id))

    @app.post(_ADMIN + "/flows/default")
    def set_default_flow(body: FlowPath, session: SessionDep, me: Who) -> dict[str, Any]:
        """The path this workspace's teams follow unless they have their own."""
        _same_workspace(body.for_workspace, me)
        path = flow.set_workspace_path(session, me, body.path or [])
        staffing.remember_setting(saved, session, "flow", me, json.dumps(path))
        return {"path": path}

    @app.post(_ADMIN + "/teams/{team_id}/flow")
    def set_team_flow(team_id: int, body: FlowPath, session: SessionDep) -> dict[str, Any]:
        """The team's own path, or (no path) back to following the workspace's."""
        team = flow.set_team_path(session, pk(team_or_404(session, team_id)), body.path)
        staffing.remember_flow(saved, team)
        return flow.describe(session, team)

    @app.post(_ADMIN + "/teams/{team_id}/flow/documenter")
    def add_documenter(team_id: int, session: SessionDep) -> dict[str, Any]:
        """The tutorial: a Documenter on the team, and a step for it just before sign-off."""
        team = team_or_404(session, team_id)
        role = staffing.add_role(session, saved, dict(flow.DOCUMENTER))
        hired = None
        on_team = session.exec(
            select(Agent).where(Agent.team_id == team.id, Agent.role_id == role.id)
        ).first()
        if on_team is None:
            members = len(session.exec(select(Agent.id).where(Agent.team_id == team.id)).all())
            if members >= team.max_agents:  # a full team makes room for one more
                staffing.set_team_size(session, saved, pk(team), team.max_agents + 1)
            hired = staffing.add_member(session, saved, team_id=pk(team), name="", role_id=pk(role))
        path = flow.with_documenter(flow.team_path(session, team))
        flow.set_team_path(session, pk(team), path)
        staffing.remember_flow(saved, team)
        return {
            **flow.describe(session, team),
            "hired": shown_name(hired, role) if hired else None,
        }

    @app.post(_ADMIN + "/teams/{team_id}/size")
    def team_size(team_id: int, body: Size, session: SessionDep) -> dict[str, Any]:
        team = staffing.set_team_size(session, saved, team_id, body.size)
        return {"team": team.name, "size": team.max_agents}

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

    @app.post(_ADMIN + "/agents/{agent_id}/delete")
    def delete_agent(agent_id: int, session: SessionDep) -> dict[str, str]:
        """Someone already off their team, gone for good with their history."""
        return {"name": deletion.delete_agent(session, saved, agent_id, memory)}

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
    def settle_request(request_id: int, what: str, session: SessionDep, me: Who) -> dict[str, int]:
        """Have a request that could not be planned tried again, or take it back."""
        if what not in ("replan", "withdraw"):
            raise HTTPException(status_code=404, detail="replan or withdraw")
        desk = OwnerDesk(session, me)
        row = desk.replan(request_id) if what == "replan" else desk.withdraw(request_id)
        return {"request": pk(row)}

    @app.post(_ADMIN + "/briefs/{brief_id}/plan-ok")
    def approve_plan(
        brief_id: int, session: SessionDep, me: Who, body: PlanAnswer | None = None
    ) -> dict[str, int]:
        plan_round = body.round if body else None
        return {"tasks": len(OwnerDesk(session, me).approve_plan(brief_id, plan_round))}

    @app.post(_ADMIN + "/briefs/{brief_id}/plan-redo")
    def redo_plan(brief_id: int, body: PlanAnswer, session: SessionDep, me: Who) -> dict[str, int]:
        return {"brief": pk(OwnerDesk(session, me).redo_plan(brief_id, body.text, body.round))}

    @app.post(_ADMIN + "/briefs/{brief_id}/replan")
    def replan_brief(brief_id: int, session: SessionDep, me: Who) -> dict[str, int]:
        return {"brief": pk(OwnerDesk(session, me).replan(brief_id, brief=True))}

    @app.post(_ADMIN + "/packages/{package_id}/{what}")
    def decide_package(
        package_id: int, what: str, body: Reason, session: SessionDep, me: Who
    ) -> dict[str, str]:
        """A person's own yes or no to a package one of their agents asked for."""
        if what not in ("approve", "reject"):
            raise HTTPException(status_code=404, detail="approve or reject")
        request = packages.get(session, package_id)
        task = session.get(Task, request.task_id)
        if task is None or not people.owns_team(session, me, task.team_id):
            raise BoardError(f"Package request {package_id} is not yours")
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
    def approve_task(task_id: int, session: SessionDep, me: Who) -> Task:
        if github is None:
            raise HTTPException(status_code=409, detail="GitHub is not set up on this server")
        return OwnerDesk(session, me).approve(task_id, github())

    # ---- joining: someone sets up their agents before they enter the office ------------
    @app.get("/office/join", include_in_schema=False)
    def join_page() -> FileResponse:
        """The lobby: a page of its own, apart from the office."""
        return FileResponse(_OFFICE_STATIC / "join.html", headers={"Cache-Control": "no-cache"})

    @app.get("/office/join/options")
    def join_options(session: SessionDep) -> dict[str, Any]:
        """What the lobby offers: team shapes to copy, projects, companies and people."""
        roles = {r.id: r.name for r in session.exec(select(Role))}
        shapes = []
        for team in teams.active_teams(session):
            members = session.exec(select(Agent).where(Agent.team_id == team.id)).all()
            if members:
                made_of = ", ".join(sorted(roles[m.role_id] for m in members))
                shapes.append({"id": team.id, "name": team.name, "roles": made_of})
        listed = people.listing(session)
        return {
            "templates": shapes,
            "projects": [
                {"id": p.id, "name": p.name}
                for p in session.exec(select(Project).order_by(col(Project.id)))
            ],
            "companies": sorted({row["company"] for row in listed}),
            "people": [
                {"id": row["id"], "name": row["name"], "set_up": row["agents"] > 0}
                for row in listed
                if not row["host"]
            ],
            "suggested_captain": staffing.suggested_captain(session),
            "personalities": list(staffing.personalities()),
        }

    @app.post("/office/join/check")
    def join_check(body: JoiningCheck, session: SessionDep, me: Who) -> dict[str, Any]:
        """The lobby asks about one step before moving on; nothing is written."""
        problems = staffing.joining_problems(
            session,
            person_name=body.name,
            password=body.password,
            new_person=body.new_person and me is None,
            captain_name=body.captain_name,
            team_name=body.team_name,
            template_id=body.template_id,
            project_id=body.project_id,
        )
        if (
            body.new_person
            and password
            and hmac.compare_digest(body.password.encode(), password.encode())
        ):
            problems["password"] = "That is the office password. Choose another."
        return {"problems": problems}

    @app.post("/office/join", status_code=201)
    def join(body: Joining, session: SessionDep, me: Who) -> dict[str, Any]:
        """Give someone a Captain and a first team, on a floor of their own."""
        if not password:
            raise HTTPException(status_code=403, detail=_NO_PASSWORD)
        brand_new = me is None and body.person_id is None and bool(body.name.strip())
        existing = None if brand_new else (me if me is not None else body.person_id)
        if (
            existing is not None
            and session.exec(
                select(Agent).where(Agent.person_id == existing, Agent.kind == AgentKind.CAPTAIN)
            ).first()
        ):
            name = session.get_one(Person, existing).name
            raise HTTPException(status_code=409, detail=f"{name} already has a Captain.")
        # Everything is checked before anything is written, so a refusal leaves nothing
        # half made: no person without a Captain, no Captain without a team.
        problems = staffing.joining_problems(
            session,
            person_name=body.name,
            password=body.password,
            new_person=brand_new,
            captain_name=body.captain_name,
            team_name=body.team_name,
            template_id=body.template_id,
            project_id=body.project_id,
        )
        if brand_new and hmac.compare_digest(body.password.encode(), password.encode()):
            problems["password"] = "That is the office password. Choose another."
        if problems:
            raise HTTPException(status_code=409, detail=" ".join(problems.values()))
        if brand_new:
            people.host(session, owner_name)
            person_id: int | None = pk(people.add(session, body.name, body.password, body.rank))
        else:
            person_id = me if me is not None else body.person_id
        if person_id is None:
            raise HTTPException(status_code=422, detail="Say who is joining.")
        person = session.get(Person, person_id)
        if person is None or person.host:
            raise HTTPException(status_code=404, detail="There is nobody like that to set up.")
        if body.company.strip():
            person.company = " ".join(body.company.split())[:60]
            session.add(person)
        captain = staffing.give_captain(
            session, saved, person, name=body.captain_name, personality=body.personality
        )
        [team] = staffing.copy_team(
            session, saved, template_id=body.template_id, count=1,
            project_id=body.project_id, name=body.team_name, person=person,
        )  # fmt: skip
        return {
            "person": person.name,
            "company": person.company,
            "captain": captain.name,
            "team": team.name,
            "note": staffing.crowding_note(session, max_running_agents),
        }

    app.mount("/office/static", _FreshStatic(directory=_OFFICE_STATIC), name="office-static")
    return app


def _channel(text: str) -> int:
    """A Discord channel id as typed; empty means none."""
    text = text.strip()
    if not text:
        return 0
    if not text.isdigit():
        raise HTTPException(
            status_code=422,
            detail="A Discord channel id is a long number: in Discord, right-click the channel "
            "and choose Copy Channel ID (Developer Mode must be on).",
        )
    return int(text)


class _FreshStatic(StaticFiles):
    """The office's own files, always checked for a newer version before being reused.

    Without this a browser keeps old scripts after an update, and the office looks unchanged.
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response
