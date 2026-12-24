"""Database tables. The board is the single source of truth for the whole system."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


def pk(row: "SQLModel") -> int:
    """The primary key of a row that has been saved."""
    row_id: int | None = getattr(row, "id", None)
    assert row_id is not None, f"{type(row).__name__} has not been saved yet"
    return row_id


class TeamType(StrEnum):
    CODE = "code"
    RESEARCH = "research"


class AgentKind(StrEnum):
    CAPTAIN = "captain"
    LEAD = "lead"
    WORKER = "worker"
    COACH = "coach"
    ARCHIVIST = "archivist"  # keeps the binder; lives in The Burrow
    ARCHITECT = "architect"  # thinks a whole project through with the owner; reads, never writes


class TaskStatus(StrEnum):
    BACKLOG = "backlog"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    IN_QA = "in_qa"
    IN_LEAD_REVIEW = "in_lead_review"
    AWAITING_SIGNOFF = "awaiting_signoff"
    IN_STEP = "in_step"  # with an extra step of its team's flow; see ``flow``
    BLOCKED = "blocked"
    DONE = "done"
    CANCELLED = "cancelled"


class QuestionStatus(StrEnum):
    OPEN = "open"
    ESCALATED = "escalated"  # the recipient passed it up; the answer will be relayed back
    ON_HOLD = "on_hold"  # decided, but the asker is not told until something else is done
    ANSWERED = "answered"


class PlanStatus(StrEnum):
    """Lifecycle of something waiting to be planned (a directive or a brief)."""

    OPEN = "open"
    CLARIFYING = "clarifying"
    AWAITING_APPROVAL = "awaiting_approval"  # a brief's plan waits for the owner's yes
    PLANNED = "planned"
    FAILED = "failed"


class Project(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    repo_owner: str
    repo_name: str
    default_branch: str = "main"
    # Named commands agents with the Run tool may run in the sandbox, e.g. test = "pytest".
    checks: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    # How the owner installs dependencies for the sandbox, and what that creates.
    setup_command: str = ""
    deps: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # Files only a role marked ``config_editor`` may change, as shell-style patterns.
    protected: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # Files no agent may change at all, the Configurator included: only the owner does.
    # For the parts that keep everything else safe, such as the guard on agents' tools.
    owner_only: list[str] = Field(default_factory=list, sa_column=Column(JSON))


class Person(SQLModel, table=True):
    """Someone with agents of their own in this office. The first is the host: the owner
    of the machine, whose password is the office password."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    host: bool = False
    # Higher outranks lower when two people's rules of engagement disagree.
    rank: int = 0
    password_hash: str = ""  # empty: cannot sign in yet (the host signs in another way)
    # The company they are with. Each company has a building; each person a floor in it.
    company: str = ""
    # A workspace: another of the host's own, with its own Claude key, budget, Captain,
    # teams and Discord channel. It never signs in; the host switches to it.
    workspace: bool = False
    # Which key its agents run on: WORKFORCE_CLAUDE_KEY_<credential> in workforce.env.
    # Empty means the login the office was set up with.
    credential: str = ""
    monthly_cap_usd: float = 0.0  # 0: none (the host's falls back to WORKFORCE_MONTHLY_CAP_USD)
    daily_cap_usd: float = 0.0  # 0: none
    discord_channel: int = 0  # 0: the host's private conversation with the bot
    created_at: datetime = Field(default_factory=utcnow)


class Team(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)  # what the room is called; the owner may change it
    # What the seed file and the office's saved changes call it. Never changes. Empty means
    # "the same as the name", which is how every team starts.
    key: str = ""
    type: TeamType
    project_id: int = Field(foreign_key="project.id")
    max_agents: int = 5
    # The team's own path for its work (see ``flow``); empty: it follows its workspace's.
    flow: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    # The team's own way a request comes in (see ``intake``); empty: its workspace's.
    intake: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    # The team's own way a question travels (see ``asking``); empty: its workspace's.
    asking: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    # The team's own list of who hands it work (see ``handoffs``); empty: its workspace's.
    handoffs: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    paused: bool = False  # a paused team starts no new work; running jobs finish
    retired: bool = False  # gone from the office and given no work; its history is kept
    theme: str = "midnight-neon"  # how the team's room looks in the office view
    # Whose team it is. None is the host's, as every team was before there were people.
    person_id: int | None = None  # a person's id; a plain number, like other soft links


class Role(SQLModel, table=True):
    """A reusable template. Agents are named individuals instantiated from a role."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    purpose: str
    instructions: str
    output_contract: str = ""
    escalation_rules: str = ""
    allowed_tools: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    write_scope: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    internet: bool = False  # may search the web and read public pages
    # If any: the only sites whose pages it may read, such as "arxiv.org". Empty: any.
    web_domains: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    can_review: bool = False
    config_editor: bool = False  # may change the project's protected files
    model: str
    task_budget_usd: float = 5.0
    max_turns: int = 40


class Agent(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    kind: AgentKind = AgentKind.WORKER
    personality: str = ""  # only for agents the owner talks to: the Captain and Leads
    role_id: int = Field(foreign_key="role.id")
    team_id: int | None = Field(default=None, foreign_key="team.id")  # None for the Captain
    model: str = ""  # the owner's choice for this one agent; empty means the role's model
    # For an agent with no team (a Captain, say): whose it is. None is the host's. An
    # agent in a team belongs to whoever the team belongs to.
    person_id: int | None = None  # a person's id; a plain number, like other soft links

    def model_under(self, role: "Role") -> str:
        """The model this agent runs on: its own if the owner chose one, else its role's."""
        return self.model or role.model


class Task(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    team_id: int = Field(foreign_key="team.id", index=True)
    title: str
    description: str = ""
    status: TaskStatus = Field(default=TaskStatus.BACKLOG, index=True)
    assignee_id: int | None = Field(default=None, foreign_key="agent.id")
    created_by: str
    urgent: bool = False  # an error report: starts before other waiting work
    brief_id: int | None = Field(default=None, foreign_key="brief.id")
    # The files the Lead said this task changes; the task was routed by them.
    files: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    attempts: int = 0  # failed tries so far; see ``ladder``
    rerouted: bool = False  # already handed on once by code after a failure
    asked_up: bool = False  # already taken up the chain of command once after failing
    # A step of the team's flow is a small task of its own on the work's branch:
    step_of: int | None = None  # the work this is a step of (a plain id)
    step: str = ""  # which step it is
    steps_done: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # on the work
    step_target: str = ""  # only on work started before paths were kept
    # The path the work travels, fixed when it starts along it; steps going on now.
    path: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    steps_running: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    last_failure: str = ""  # what went wrong last time, told to whoever tries next
    summary: str = ""  # what the assignee reported on its latest run
    review_rounds: int = 0
    branch: str | None = None
    pr_url: str | None = None
    # Where the repository's own checks on the pull request stand. While they are waiting
    # the owner is not told the task is ready; see ``workflows/integration``.
    ci: str = ""
    ci_since: datetime | None = None  # when the wait began
    ci_looked_at: datetime | None = None  # when GitHub was last asked
    blocked_reason: str | None = None
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class TaskEvent(SQLModel, table=True):
    """Append-only audit trail of everything that happens to a task."""

    id: int | None = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="task.id", index=True)
    actor: str
    kind: str
    detail: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Directive(SQLModel, table=True):
    """Something a person asked their Captain for."""

    id: int | None = Field(default=None, primary_key=True)
    person_id: int | None = None  # who asked; None is the host
    text: str
    status: PlanStatus = Field(default=PlanStatus.OPEN, index=True)
    detail: str = ""
    urgent: bool = False  # an error report: starts before other waiting work
    created_at: datetime = Field(default_factory=utcnow)


class Brief(SQLModel, table=True):
    """Work handed to a team's Lead, by the Captain or directly by the owner."""

    id: int | None = Field(default=None, primary_key=True)
    directive_id: int | None = Field(default=None, foreign_key="directive.id")
    team_id: int = Field(foreign_key="team.id", index=True)
    text: str
    status: PlanStatus = Field(default=PlanStatus.OPEN, index=True)
    detail: str = ""
    urgent: bool = False  # an error report: starts before other waiting work
    created_by: str
    # What those who looked at it before the Lead planned it said: [{role, text}].
    notes: list[dict[str, str]] = Field(default_factory=list, sa_column=Column(JSON))
    feedback: str = ""  # why the owner sent the Lead's last plan back
    plan_round: int = 0  # which plan is waiting for the owner, so an old "yes" is refused
    created_at: datetime = Field(default_factory=utcnow)


class Question(SQLModel, table=True):
    """A question sent one level up the chain of command.

    The first question about something names its subject (a task, brief or directive).
    Each escalation is a new row pointing at the question it passes up via ``parent_id``.
    """

    id: int | None = Field(default=None, primary_key=True)
    asker_id: int = Field(foreign_key="agent.id")
    recipient_id: int | None = Field(default=None, foreign_key="agent.id")  # None = the owner
    text: str
    status: QuestionStatus = Field(default=QuestionStatus.OPEN, index=True)
    answer: str = ""
    answered_by: str = ""
    parent_id: int | None = Field(default=None, foreign_key="question.id")
    task_id: int | None = Field(default=None, foreign_key="task.id")
    brief_id: int | None = Field(default=None, foreign_key="brief.id")
    directive_id: int | None = Field(default=None, foreign_key="directive.id")
    created_at: datetime = Field(default_factory=utcnow)
    answered_at: datetime | None = None


class Transcript(SQLModel, table=True):
    """One agent run: what it was asked and exactly what it replied."""

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="agent.id", index=True)
    agent_label: str
    about: str = Field(index=True)  # the job, for example "task:3" or "question:7"
    prompt: str
    reply: str
    ok: bool
    cost_usd: float = 0.0
    turns: int = 0
    # Whose workspace's key paid for it: None is the main one. Usually the agent's own;
    # the Architect is paid for by the workspace it was talking in.
    charged_to: int | None = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=utcnow)


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"


class Notification(SQLModel, table=True):
    """A message for the owner. Held back outside notification hours unless urgent."""

    id: int | None = Field(default=None, primary_key=True)
    dedupe_key: str = Field(unique=True, index=True)  # the same event is announced once
    text: str
    urgent: bool = False  # a direct reply to the owner; sent at any hour
    question_id: int | None = Field(default=None, foreign_key="question.id")
    status: NotificationStatus = Field(default=NotificationStatus.PENDING, index=True)
    # The chat message that announced it, so a reply to it can be matched.
    message_id: int | None = Field(default=None, index=True)
    attachment: str = ""  # a file to send with it, such as the morning brief
    person_id: int | None = None  # whose workspace it belongs to; sent to that channel
    created_at: datetime = Field(default_factory=utcnow)
    sent_at: datetime | None = None


class ChatStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    FAILED = "failed"


class ChatMessage(SQLModel, table=True):
    """Something the owner asked the Captain in conversation, and the Captain's reply."""

    id: int | None = Field(default=None, primary_key=True)
    text: str
    reply: str = ""
    status: ChatStatus = Field(default=ChatStatus.OPEN, index=True)
    # Who he was talking to: a Team Lead he addressed by name, else the Captain.
    agent_id: int | None = None
    person_id: int | None = None  # whose workspace it was said in; None is the host's
    created_at: datetime = Field(default_factory=utcnow)


class Highlight(SQLModel, table=True):
    """Something an agent judged the owner would want to know: a finding, a choice and
    its reason, a risk. Gathered for the morning brief; never the routine."""

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="agent.id")
    team_id: int | None = Field(default=None, foreign_key="team.id")
    about: str = ""  # the job it came from, such as "task:12"
    text: str
    created_at: datetime = Field(default_factory=utcnow, index=True)


class Activity(SQLModel, table=True):
    """Which agents are running right now. A row exists only while its job runs."""

    agent_id: int = Field(primary_key=True, foreign_key="agent.id")
    about: str
    started_at: datetime = Field(default_factory=utcnow)


class DrillResult(SQLModel, table=True):
    """How one agent did on one fitness drill."""

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="agent.id", index=True)
    agent_label: str
    drill: str = Field(index=True)
    title: str
    passed: bool
    detail: str = ""
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=utcnow)


class DrillTarget(StrEnum):
    """Which kind of job a Coach-written drill tests."""

    CAPTAIN = "captain"
    LEAD = "lead"
    QA = "qa"
    WORKER = "worker"


class IncidentStatus(StrEnum):
    OPEN = "open"  # passed on by the Captain, waiting for the Coach
    DRILLED = "drilled"  # the Coach wrote a drill for it
    DISMISSED = "dismissed"  # the Coach found nothing to train


class RetrainingStatus(StrEnum):
    DUE = "due"  # the agent takes the drill at its next free moment
    COACHING = "coaching"  # failed; the Coach is adjusting the role's instructions
    PASSED = "passed"
    FAILED = "failed"  # still failing after the allowed rounds; needs the owner


class Incident(SQLModel, table=True):
    """Something an agent got wrong on real work."""

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="agent.id", index=True)
    agent_label: str
    kind: str  # scope, malformed, review, rejected, reported
    detail: str
    task_id: int | None = Field(default=None, foreign_key="task.id")
    status: IncidentStatus = Field(default=IncidentStatus.OPEN, index=True)
    outcome: str = ""  # why it was dismissed, or why no drill could be written
    created_at: datetime = Field(default_factory=utcnow)


class CoachDrill(SQLModel, table=True):
    """A drill the Coach wrote after an incident. Part of the fitness test from then on."""

    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)
    # The mistake it was written from; none once that agent has been deleted for good.
    incident_id: int | None = Field(default=None, foreign_key="incident.id")
    target: DrillTarget
    title: str
    lesson: str
    situation: str
    files: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    rules: list[dict[str, str]] = Field(default_factory=list, sa_column=Column(JSON))
    # Role names the drill is for. Empty means every role doing that kind of job.
    roles: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    active: bool = True
    created_at: datetime = Field(default_factory=utcnow)


class Retraining(SQLModel, table=True):
    """One agent owing one drill."""

    id: int | None = Field(default=None, primary_key=True)
    drill_id: int = Field(foreign_key="coachdrill.id", index=True)
    agent_id: int = Field(foreign_key="agent.id", index=True)
    status: RetrainingStatus = Field(default=RetrainingStatus.DUE, index=True)
    rounds: int = 0
    ordered_by: str = ""
    detail: str = ""


class TeamReview(SQLModel, table=True):
    """A Lead still has to decide who else on the team takes a new drill."""

    id: int | None = Field(default=None, primary_key=True)
    drill_id: int = Field(foreign_key="coachdrill.id", index=True)
    team_id: int = Field(foreign_key="team.id")
    done: bool = False
    decision: str = ""


LESSON_CHARS = 1000  # longest rule a role can be given; longer is refused, never cut


class Lesson(SQLModel, table=True):
    """A rule added to a role: by the Coach after a failed drill, by a standard, or by the owner."""

    id: int | None = Field(default=None, primary_key=True)
    role_id: int = Field(foreign_key="role.id", index=True)
    drill_id: int | None = Field(default=None, foreign_key="coachdrill.id")  # none: the owner's
    text: str
    created_at: datetime = Field(default_factory=utcnow)


class EngagementRule(SQLModel, table=True):
    """A rule of engagement: what ``source`` does before it contacts ``target``.

    Each side is a selector: one agent (``agent:7``), everyone with a role
    (``role:Tester``), a whole team (``team:2``), everyone doing a kind of job
    (``kind:worker``), or the owner (``owner``). The most exact rule for a pair wins.
    """

    __table_args__ = (UniqueConstraint("source", "target"),)

    id: int | None = Field(default=None, primary_key=True)
    source: str = Field(index=True)
    target: str
    guidance: str = ""  # in the owner's words: when to contact, and when not to
    check_first: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # More contacts than this in a day marks the line as noisy. Nothing is ever held back.
    per_day: int = 0
    created_at: datetime = Field(default_factory=utcnow)


class Setting(SQLModel, table=True):
    """A single owner-chosen value, such as how agents should write to him."""

    key: str = Field(primary_key=True)
    value: str


class PackageStatus(StrEnum):
    PENDING = "pending"  # waiting for a decision
    APPROVED = "approved"  # being added by the Configurator
    INSTALLED = "installed"
    REJECTED = "rejected"
    FAILED = "failed"  # approved and merged, but installing it for the sandbox failed


class PackageRequest(SQLModel, table=True):
    """A worker's request for a package the project does not have yet."""

    id: int | None = Field(default=None, primary_key=True)
    question_id: int = Field(foreign_key="question.id", index=True)
    task_id: int = Field(foreign_key="task.id")
    project_id: int = Field(foreign_key="project.id")
    name: str
    version: str
    reason: str
    dev: bool = False  # needed for building and testing only
    ecosystem: str = "npm"  # where it comes from: "npm" or "pypi"
    facts: str = ""
    status: PackageStatus = Field(default=PackageStatus.PENDING, index=True)
    decided_by: str = ""
    note: str = ""
    install_task_id: int | None = Field(default=None, foreign_key="task.id")
    created_at: datetime = Field(default_factory=utcnow)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"  # it ran to the end, whatever its exit code
    STOPPED = "stopped"  # it ran out of time or memory and was stopped
    REFUSED = "refused"  # it could never fit this machine
    CANCELLED = "cancelled"


class RunJob(SQLModel, table=True):
    """One thing run in the sandbox: a check, or an experiment an agent asked for."""

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    team_id: int | None = Field(default=None, foreign_key="team.id")
    agent_id: int | None = Field(default=None, foreign_key="agent.id")
    task_id: int | None = Field(default=None, foreign_key="task.id", index=True)
    question_id: int | None = Field(default=None, foreign_key="question.id")
    kind: str = "check"  # "check": an agent waits for it; "experiment": the task waits
    name: str  # the owner's name for the command
    key: str = Field(index=True)  # what earlier runs of the same thing are found by
    command: str
    cwd: str = ""  # where it runs; for an experiment, set when it starts
    branch: str = ""  # an experiment runs the code on this branch
    links: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    reason: str = ""  # why the agent wants it
    size: str = "quick"  # quick, medium or long
    estimate_seconds: int = 120
    guessed: bool = True  # the estimate is a best guess, not taken from earlier runs
    limit_seconds: int = 240
    cores: int = 1
    memory_gb: float = 1.0
    urgent: bool = False
    priority: int = 0  # higher goes first; raised by the owner
    status: RunStatus = Field(default=RunStatus.QUEUED, index=True)
    detail: str = ""  # why it was refused or stopped
    exit_code: int | None = None
    output: str = ""
    seconds: float = 0.0
    peak_memory_gb: float = 0.0
    kept: str = ""  # folder with what a stopped run left behind, until it is used
    created_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None
