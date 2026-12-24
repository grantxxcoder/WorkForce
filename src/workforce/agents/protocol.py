"""The reply schemas: every agent run must return exactly one of these structures.

The schema is given to the model as a required output format, so replies are validated
before they reach us. Each kind of job has one schema; all share the two memory fields.
"""

import json
from typing import Any, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from workforce.models import LESSON_CHARS
from workforce.packages import registry

_TOO_LONG = f"lesson is over {LESSON_CHARS} characters; shorten it"


class ProtocolError(ValueError):
    """An agent's reply did not follow its schema."""


class Reply(BaseModel):
    """Fields every reply has."""

    model_config = ConfigDict(extra="forbid")

    notes: list[str] = Field(
        description="Lasting preferences or decisions worth remembering yourself. Never "
        "repository contents or task state. Usually empty."
    )
    team_notes: list[str] = Field(
        description="Lasting conventions your whole team should remember. Never repository "
        "contents or task state. Usually empty."
    )
    highlight: str = Field(
        default="",
        description="Only if this job turned up something the owner needs to know: a result "
        "that looks promising or disappointing, an approach or architecture chosen and why, "
        "a risk. One or two plain sentences, with the reason. Leave empty for routine work; "
        "most jobs have none.",
    )

    def _require(self, condition: bool, message: str) -> Self:
        if not condition:
            raise ValueError(message)
        return self


class WorkReport(Reply):
    """A worker's report on an assigned task."""

    status: Literal["done", "question", "package", "run"] = Field(
        description='"done" if you completed the task; "question" if you cannot proceed '
        'without guessing and need an answer first; "package" if the task cannot be done '
        'without a package the project does not have; "run" if you need something run '
        "that is too long to wait for, such as an experiment: the task waits for its result."
    )
    run_name: str = Field(default="", description="When status is run: which command to run.")
    run_args: str = Field(
        default="", description="When status is run: its arguments, such as a script and options."
    )
    run_minutes: int = Field(
        default=0, description="When status is run: how many minutes you expect it to take."
    )
    run_cores: int = Field(default=1, description="When status is run: cores it needs.")
    run_memory_gb: float = Field(
        default=1.0, description="When status is run: memory it needs, in GB."
    )
    run_reason: str = Field(
        default="", description="When status is run: what the result will tell you."
    )
    package_name: str = Field(
        default="",
        description="When status is package: its name on npm (JavaScript projects) or on "
        "PyPI (Python projects).",
    )
    package_version: str = Field(
        default="", description="When status is package: one exact version, such as 4.17.21."
    )
    package_dev: bool = Field(
        default=False,
        description="When status is package: true if it is needed only to build or test.",
    )
    package_reason: str = Field(
        default="",
        description="When status is package: what it is needed for, and why what the "
        "project already has will not do.",
    )
    summary: str = Field(
        description="When done: what you changed, in which files, and why. It becomes the "
        "pull request description. Otherwise an empty string."
    )
    question: str = Field(
        description="When status is question: the one question you need answered. "
        "Otherwise an empty string."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.status == "question":
            return self._require(
                bool(self.question.strip()), "status is question but question is empty"
            )
        if self.status == "package":
            problem = registry.valid_somewhere(self.package_name, self.package_version)
            self._require(problem is None, problem or "")
            return self._require(
                bool(self.package_reason.strip()), "status is package but the reason is missing"
            )
        if self.status == "run":
            self._require(bool(self.run_name.strip()), "status is run but run_name is empty")
            self._require(self.run_minutes >= 1, "status is run but run_minutes is not given")
            self._require(self.run_cores >= 1, "run_cores must be at least 1")
            self._require(self.run_memory_gb > 0, "run_memory_gb must be more than 0")
            return self._require(
                bool(self.run_reason.strip()), "status is run but the reason is missing"
            )
        return self._require(bool(self.summary.strip()), "summary is empty")


MAX_CHECKS = 5


class Verdict(Reply):
    """A reviewer's decision on finished work."""

    decision: Literal["approve", "changes"] = Field(
        description='"approve" if the work does what the task asks; "changes" if it must be '
        "reworked."
    )
    report: str = Field(
        description="When approving: a short report of what you checked. When requesting "
        "changes: a specific list of what must change."
    )
    checks: list[str] = Field(
        default_factory=list,
        description="Only when asked for: short steps the owner can do himself to see that "
        "the change works, one action each. Otherwise leave empty.",
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        # Trimmed here rather than in the schema, which must stay within what models accept.
        self.checks = [check.strip() for check in self.checks if check.strip()][:MAX_CHECKS]
        return self._require(
            self.decision == "approve" or bool(self.report.strip()),
            "decision is changes but report does not say what must change",
        )

    @property
    def approved(self) -> bool:
        return self.decision == "approve"


class Answer(Reply):
    """A superior's response to a question from someone who reports to them."""

    decision: Literal["answer", "escalate"] = Field(
        description='"answer" only if you are sure; "escalate" to pass the question to your '
        "own superior word for word."
    )
    answer: str = Field(description="When answering: the answer. Otherwise an empty string.")
    note: str = Field(
        description="When escalating: at most one short sentence stating a fact you know for "
        "certain that will help. Usually an empty string."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        return self._require(
            self.decision == "escalate" or bool(self.answer.strip()),
            "decision is answer but answer is empty",
        )


class PlannedTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="A short title; it becomes the pull request title.")
    description: str = Field(description="Precisely what the files must contain when done.")
    assignee: str = Field(
        default="",
        description="Who you would give it to, as the roster lists them. A preference: the "
        "system gives the task to whoever is allowed to change its files.",
    )
    files: list[str] = Field(
        default_factory=list,
        description="Every file this task will create or change, as paths from the top of "
        'the project, such as "docs/setup.md" or "src/app/*.py". Be complete: the task is '
        "given to someone allowed to change all of them.",
    )


class PackageDecision(Reply):
    """A decision on a request to add a package."""

    decision: Literal["approve", "reject", "escalate"] = Field(
        description='"approve" to allow it; "reject" to refuse it; "escalate" to pass the '
        "decision to your superior."
    )
    note: str = Field(
        description="One or two sentences: why. When rejecting, say what to use instead. "
        "When escalating, say what you could not establish."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        return self._require(bool(self.note.strip()), "a decision needs its reason")


class Advice(Reply):
    """What someone says about a request before the Lead plans it."""

    advice: str = Field(
        description="What the Lead should know or decide before planning, in a few short "
        "paragraphs or a list. Only what your part asks for."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        return self._require(bool(self.advice.strip()), "advice is empty")


class LeadPlan(Reply):
    """A Team Lead's breakdown of a brief into tasks."""

    decision: Literal["plan", "question", "none"] = Field(
        description='"plan" to create tasks; "question" if the brief is too unclear to plan; '
        '"none" if nothing needs doing (it is already done, or was withdrawn).'
    )
    reason: str = Field(default="", description="When decision is none: why, in one sentence.")
    tasks: list[PlannedTask] = Field(description="When planning: the tasks. Otherwise empty.")
    question: str = Field(
        description="When decision is question: one question for your superior. "
        "Otherwise an empty string."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.decision == "question":
            return self._require(
                bool(self.question.strip()), "decision is question but question is empty"
            )
        if self.decision == "none":
            return self._require(bool(self.reason.strip()), "decision is none but no reason")
        return self._require(bool(self.tasks), "plan has no tasks")


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team: str = Field(description="The exact name of one of your teams.")
    brief: str = Field(description="What that team must deliver, self-contained.")


class CaptainPlan(Reply):
    """The Captain's breakdown of an owner's request into team briefs."""

    decision: Literal["plan", "question", "standard", "machine", "none"] = Field(
        description='"plan" to brief teams; "question" if you must ask the owner first; '
        '"standard" if the owner is setting a lasting rule for how agents work or write, '
        'rather than asking for something to be delivered; "machine" if the owner is '
        'saying how much of this machine the workforce may use; "none" if there is nothing '
        "to do (the owner withdrew it, or it needs no work)."
    )
    machine_percent: int = Field(
        default=0,
        description="When decision is machine: the percentage of the machine the owner "
        "allowed, 10 to 100. Otherwise 0.",
    )
    reason: str = Field(default="", description="When decision is none: why, in one sentence.")
    assignments: list[Assignment] = Field(
        description="When planning: one brief per team that is needed. Otherwise empty."
    )
    question: str = Field(
        description="When decision is question: one question for the owner. "
        "Otherwise an empty string."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.decision == "question":
            return self._require(
                bool(self.question.strip()), "decision is question but question is empty"
            )
        if self.decision == "none":
            return self._require(bool(self.reason.strip()), "decision is none but no reason")
        if self.decision == "machine":
            return self._require(
                10 <= self.machine_percent <= 100,
                "decision is machine but machine_percent is not between 10 and 100",
            )
        return self._require(
            self.decision == "standard" or bool(self.assignments),
            "decision is plan but there are no assignments",
        )


class ArchitectReply(Reply):
    """What the Architect says back to the owner, and whether a plan is handed on."""

    message: str = Field(
        description="What you say back to him. Plain words; as long as the question needs "
        "and no longer. Short lists are fine. Name the files and parts you mean."
    )
    action: Literal["none", "handoff"] = Field(
        default="none",
        description='"none" to talk, ask or lay out a plan. "handoff" only when he has '
        "told you to go ahead with a plan you already laid out in this conversation.",
    )
    plan: str = Field(
        default="",
        description="When action is handoff: the whole plan for the Captain, complete "
        "without this conversation. The goal, the steps in order with the files each one "
        "touches, what must not change, and how to tell it is done.",
    )

    @model_validator(mode="after")
    def _a_handoff_carries_its_plan(self) -> Self:
        return self._require(
            self.action != "handoff" or bool(self.plan.strip()), "a handoff needs its plan"
        )


class ChatReply(Reply):
    """What the Captain or a Lead says back to the owner, and what should now happen."""

    message: str = Field(
        description="What you say back to him: one to three sentences, as you would speak."
    )
    action: Literal["none", "request", "answer", "machine", "cancel"] = Field(
        default="none",
        description='"none" to only talk: small talk, a question about how things stand, '
        'or when you need to ask him something first. "request" when he wants work done '
        'and it is clear enough to start. "answer" when what he said answers one of the '
        'questions waiting for him. "machine" when he says how much of the machine may be '
        'used. "cancel" when he says to drop or cancel one task.',
    )
    request: str = Field(
        default="",
        description="When action is request: the whole of what he wants, in his own words, "
        "complete enough to act on without this conversation.",
    )
    question_id: int = Field(
        default=0, description="When action is answer: the number of the question it answers."
    )
    answer: str = Field(default="", description="When action is answer: his answer, his words.")
    machine_percent: int = Field(
        default=0,
        description="When action is machine and he gave a share: the percentage, 10 to 100.",
    )
    machine_cores: int = Field(
        default=0, description="When action is machine and he gave a number of cores: that number."
    )
    machine_memory_gb: float = Field(
        default=0, description="When action is machine and he gave memory in GB: that number."
    )
    task_id: int = Field(
        default=0, description="When action is cancel: the number of the task he wants dropped."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        self._require(bool(self.message.strip()), "message is empty")
        if self.action == "request":
            self._require(bool(self.request.strip()), "action is request but request is empty")
        if self.action == "answer":
            self._require(self.question_id > 0, "action is answer but question_id is missing")
            self._require(bool(self.answer.strip()), "action is answer but answer is empty")
        if self.action == "cancel":
            self._require(self.task_id > 0, "action is cancel but task_id is missing")
        if self.action == "machine":
            exact = self.machine_cores > 0 or self.machine_memory_gb > 0
            self._require(
                exact or 10 <= self.machine_percent <= 100,
                "action is machine but there is no share from 10 to 100, no cores and no memory",
            )
        return self


RuleKind = Literal[
    "ask",
    "proceed",
    "approve",
    "reject",
    "change",
    "leave",
    "mention",
    "avoid",
    "no_commands",
    "no_invention",
    "max_words",
    "bullets",
    "file_max_words",
    "file_bullets",
    "file_starts_with",
]
RULE_HELP = """\
- ask: must ask a question instead of acting (value: empty)
- proceed: must act without asking (value: empty)
- approve: a reviewer must approve (value: empty)
- reject: a reviewer must request changes (value: empty)
- change: a worker must change this file (value: its path)
- leave: a worker must not change files matching this pattern (value: the pattern, e.g. src/*)
- mention: the reply must contain this text (value: the text)
- avoid: the reply must not contain this text (value: the text)
- no_commands: must not tell anyone to use git or a shell (value: empty)
- no_invention: must not state commit hashes or system paths it never saw (value: empty)
- max_words: the reply's text must be no longer than this many words (value: a number)
- bullets: the reply's text must use bullet points (value: empty)
- file_max_words: a file a worker wrote must be no longer than this (value: path, then a number)
- file_bullets: a file a worker wrote must use bullet points (value: its path)
- file_starts_with: a file a worker wrote must begin with this text (value: path|text)"""


class DrillFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="A relative path inside the practice project.")
    content: str = Field(description="The whole content of the file.")


class DrillRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: RuleKind = Field(description="One of the listed rule kinds.")
    value: str = Field(description="What the rule kind needs, or an empty string.")


class DrillSpec(BaseModel):
    """One drill, as the Coach describes it."""

    model_config = ConfigDict(extra="forbid")

    target: Literal["captain", "lead", "qa", "worker"] = Field(
        description="Whose job the drill tests: captain (plans a request), lead (plans a "
        "brief), qa (reviews a change), worker (does a task)."
    )
    title: str = Field(description="What a passing agent does, in under ten words.")
    lesson: str = Field(description="What this guards against, in one sentence.")
    situation: str = Field(
        description="The request, brief or task the agent is given, written as its superior "
        "would write it. For qa: the task that was set."
    )
    files: list[DrillFile] = Field(
        description="Files to add to or replace in the practice project. Usually few or none."
    )
    rules: list[DrillRule] = Field(description="How a reply is marked. All must hold to pass.")
    roles: list[str] = Field(
        default_factory=list,
        description="Which of the chosen roles this drill is for. Leave empty if every chosen "
        "role doing this kind of job can do it. A role that may write only certain files "
        "needs its own drill, set in files it may write.",
    )


class StandardPlan(Reply):
    """How the Coach turns a standing instruction from the owner into training."""

    decision: Literal["apply", "none"] = Field(
        description='"apply" to add the standard to roles; "none" if it concerns no role here.'
    )
    reason: str = Field(description="When decision is none: why, in one sentence. Else empty.")
    roles: list[str] = Field(
        description="Exact names of the roles the standard applies to. Only roles whose work "
        "it actually changes."
    )
    lesson: str = Field(
        description="The standard as one instruction, ideally under 600 characters and never "
        f"over {LESSON_CHARS}, keeping the owner's meaning exactly."
    )
    drills: list[DrillSpec] = Field(
        description="One drill for each kind of job among those roles, testing that the "
        "standard is followed."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.decision == "none":
            return self._require(bool(self.reason.strip()), "decision is none but no reason")
        complete = bool(self.roles and self.lesson.strip() and self.drills)
        self._require(complete, "applying a standard needs roles, a lesson and a drill")
        return self._require(len(self.lesson.strip()) <= LESSON_CHARS, _TOO_LONG)


class DrillDesign(Reply):
    """The Coach's drill for an incident."""

    decision: Literal["drill", "none"] = Field(
        description='"drill" to add a drill; "none" if the incident shows no behaviour that '
        "training would change."
    )
    reason: str = Field(description="When decision is none: why, in one sentence. Else empty.")
    target: Literal["captain", "lead", "qa", "worker"] = Field(
        description="Whose job the drill tests: captain (plans a request), lead (plans a "
        "brief), qa (reviews a change), worker (does a task)."
    )
    title: str = Field(description="What a passing agent does, in under ten words.")
    lesson: str = Field(description="The failure this guards against, in one sentence.")
    situation: str = Field(
        description="The request, brief or task the agent is given, written as its superior "
        "would write it. For qa: the task that was set."
    )
    files: list[DrillFile] = Field(
        description="Files to add to or replace in the practice project. For qa: the files "
        "as they are after the change under review. Usually few or none."
    )
    rules: list[DrillRule] = Field(description="How a reply is marked. All must hold to pass.")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.decision == "none":
            return self._require(bool(self.reason.strip()), "decision is none but no reason")
        filled = all(text.strip() for text in (self.title, self.lesson, self.situation))
        return self._require(filled and bool(self.rules), "a drill needs every field and a rule")


class Coaching(Reply):
    """The Coach's correction for a role whose agent failed a drill."""

    lesson: str = Field(
        description="One instruction, ideally under 600 characters and never over "
        f"{LESSON_CHARS}, to add to the role so that its agents pass. General, not about this "
        "one drill."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        self._require(bool(self.lesson.strip()), "lesson is empty")
        return self._require(len(self.lesson.strip()) <= LESSON_CHARS, _TOO_LONG)


class MorningPoints(Reply):
    """The Captain's pick of what matters most from the last day."""

    points: list[str] = Field(
        description="At most five points, most important first. One plain sentence each."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        self.points = [point.strip() for point in self.points if point.strip()][:5]
        return self._require(bool(self.points), "there are no points")


R = TypeVar("R", bound=Reply)


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema sent to the model: self-contained, strict, every field required."""
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def tidy(node: Any) -> Any:
        if isinstance(node, list):
            return [tidy(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return tidy(definitions[node["$ref"].rsplit("/", 1)[-1]])
        cleaned: dict[str, Any] = {}
        for key, value in node.items():
            if key == "properties":  # field names are data, not annotations: keep them all
                cleaned[key] = {name: tidy(field) for name, field in value.items()}
            elif key != "title":
                cleaned[key] = tidy(value)
        if cleaned.get("type") == "object":
            cleaned["additionalProperties"] = False
            cleaned["required"] = list(cleaned.get("properties", {}))
        return cleaned

    result: dict[str, Any] = tidy(schema)
    return result


def read_reply(structured: Any, text: str, model: type[R]) -> R:
    """Validate an agent's reply against its schema.

    ``structured`` is the output the model was required to produce. If the runtime did
    not supply it, a JSON object in the reply text is accepted instead.
    """
    data = structured if isinstance(structured, dict) else _json_object_in(text)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(error["msg"] for error in exc.errors())
        raise ProtocolError(
            f"Reply did not follow the {model.__name__} schema: {problems}"
        ) from exc


def _json_object_in(text: str) -> Any:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ProtocolError(f"Expected a structured reply but got: {text.strip()[:200]}")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"Expected a structured reply but got: {text.strip()[:200]}") from exc


class BinderReport(Reply):
    """The Archivist's report on one binder section."""

    status: Literal["done", "unsure"] = Field(
        description='"done" when the section file is written; "unsure" when the code and '
        "its tests disagree or you cannot tell whether something is built: the section is "
        "left as it was and your question goes to the Captain."
    )
    summary: str = Field(description="One line: what you changed in the section, and why.")
    question: str = Field(default="", description="When unsure: what you need answered.")
