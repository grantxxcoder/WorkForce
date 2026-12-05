"""The reply schemas: every agent run must return exactly one of these structures.

The schema is given to the model as a required output format, so replies are validated
before they reach us. Each kind of job has one schema; all share the two memory fields.
"""

import json
from typing import Any, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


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

    def _require(self, condition: bool, message: str) -> Self:
        if not condition:
            raise ValueError(message)
        return self


class WorkReport(Reply):
    """A worker's report on an assigned task."""

    status: Literal["done", "question"] = Field(
        description='"done" if you completed the task; "question" if you cannot proceed '
        "without guessing and need an answer first."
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
    assignee: str = Field(description="The name of exactly one worker on your team.")


class LeadPlan(Reply):
    """A Team Lead's breakdown of a brief into tasks."""

    decision: Literal["plan", "question"] = Field(
        description='"plan" to create tasks; "question" if the brief is too unclear to plan.'
    )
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
        return self._require(bool(self.tasks), "plan has no tasks")


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team: str = Field(description="The exact name of one of your teams.")
    brief: str = Field(description="What that team must deliver, self-contained.")


class CaptainPlan(Reply):
    """The Captain's breakdown of an owner's request into team briefs."""

    decision: Literal["plan", "question"] = Field(
        description='"plan" to brief teams; "question" if you must ask the owner first.'
    )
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
        return self._require(
            bool(self.assignments), "decision is plan but there are no assignments"
        )


class ChatReply(Reply):
    """The Captain's reply to the owner in conversation."""

    message: str = Field(
        description="Your reply to the owner: short, plain text, based only on the status "
        "report you were given."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        return self._require(bool(self.message.strip()), "message is empty")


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
