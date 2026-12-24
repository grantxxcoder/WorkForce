"""Request and response shapes for the HTTP API."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from workforce.models import Agent, Brief, Directive, Question, Task, TaskEvent, TaskStatus


class TaskCreate(BaseModel):
    team_id: int
    title: str = Field(min_length=1, max_length=200)
    description: str = ""


class TaskAssign(BaseModel):
    agent_id: int


class TaskTransition(BaseModel):
    status: TaskStatus
    detail: str = ""


class TaskDetail(BaseModel):
    task: Task
    assignee: str | None
    events: list[TaskEvent]


class AgentView(BaseModel):
    agent: Agent
    label: str


class QuestionView(BaseModel):
    question: Question
    asker: str
    recipient: str
    about: str


class Reason(BaseModel):
    text: str = ""


class BoardView(BaseModel):
    project_id: int
    columns: dict[TaskStatus, list[Task]]


class Text(BaseModel):
    text: str = Field(min_length=1)


class NewWorkspace(BaseModel):
    """A workspace of the host's own, on a Claude key of its own."""

    name: str = Field(min_length=1, max_length=30)
    credential: str  # its name in workforce.env, after WORKFORCE_CLAUDE_KEY_
    monthly_cap_usd: float = Field(default=0.0, ge=0)
    daily_cap_usd: float = Field(default=0.0, ge=0)
    discord_channel: str = ""
    captain_name: str = ""
    personality: str = ""
    team_name: str = ""
    template_id: int | None = None
    project_id: int | None = None


class WorkspaceSettings(BaseModel):
    """Only what is given changes."""

    name: str | None = None
    credential: str | None = None
    monthly_cap_usd: float | None = Field(default=None, ge=0)
    daily_cap_usd: float | None = Field(default=None, ge=0)
    discord_channel: str | None = None


class RoleLook(BaseModel):
    """A role's look: any of shirt, hair, skin (#rrggbb), style, hat, glasses. Empty resets."""

    role: str
    look: dict[str, Any] = Field(default_factory=dict)


class PlanAnswer(BaseModel):
    """The owner's yes or no to a Lead's plan: ``round`` names the plan he saw, so a yes
    to a plan since replaced is refused. ``text``: what to change, for a no."""

    text: str = ""
    round: int | None = None


class IntakeChange(BaseModel):
    """A workspace's default way in, who receives its requests ("captain" or a team id),
    or both."""

    path: list[dict[str, Any]] | None = None
    receiver: str | int | None = None
    for_workspace: str | None = None


class HandoffChange(BaseModel):
    """Which teams the Captain gives requests to ("every" or ids), and which roles a Lead
    gives tasks to (["anyone"] or role names; None for a team: its workspace's)."""

    captain_briefs: list[int] | str | None = None
    lead_gives_to: list[str] | None = None
    for_workspace: str | None = None


class FlowPath(BaseModel):
    """A path, step by step (see ``flow``). None for a team: follow the workspace's.

    ``path`` must be given, even as null, and nothing else may be: a request from an
    older office that sent ``steps`` is refused rather than read as "follow the default".
    """

    model_config = ConfigDict(extra="forbid")

    path: list[dict[str, Any]] | None
    for_workspace: str | None = None  # a default's workspace as read: "" is the main one


class Size(BaseModel):
    size: int


class BriefCreate(BaseModel):
    team_id: int
    text: str = Field(min_length=1)


class InboxView(BaseModel):
    questions: list[QuestionView]
    awaiting_signoff: list[Task]
    blocked: list[Task]
    failed_directives: list[Directive]
    failed_briefs: list[Brief]


class TeamCopies(BaseModel):
    template_id: int
    name: str
    count: int = 1
    project_id: int


class NewMember(BaseModel):
    name: str = ""  # empty: an internal name is chosen; only Leads are shown by name
    role_id: int


class RoleChange(BaseModel):
    write_scope: list[str]
    allowed_tools: list[str]


class Mistake(BaseModel):
    role: str
    text: str


class RuleOfEngagement(BaseModel):
    """What ``source`` does before contacting ``target``; each is a selector."""

    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    guidance: str = ""
    check_first: list[str] = []
    per_day: int = Field(default=0, ge=0, le=1000)


class NewPerson(BaseModel):
    name: str = Field(min_length=1)
    password: str = ""  # empty: they exist and can own teams, but cannot sign in yet
    rank: int = Field(default=0, ge=0, le=99)  # the host is 100, above everyone


class Rank(BaseModel):
    rank: int = Field(ge=0, le=99)


class Joining(BaseModel):
    """What someone sets up before their agents enter the office."""

    person_id: int | None = None  # only the host says for whom; anyone else is themselves
    # Someone brand new, added in the same step (host only, and only without person_id).
    name: str = ""
    password: str = ""
    rank: int = Field(default=0, ge=0, le=99)
    company: str = ""
    captain_name: str = ""  # empty: a name is chosen
    personality: str = ""
    team_name: str = Field(min_length=1)
    template_id: int  # the team whose structure the new one copies
    project_id: int


class JoiningCheck(BaseModel):
    """One lobby step, checked before the next: only the fields given are looked at."""

    name: str = ""
    password: str = ""
    new_person: bool = False
    captain_name: str = ""
    team_name: str = ""
    template_id: int | None = None
    project_id: int | None = None
