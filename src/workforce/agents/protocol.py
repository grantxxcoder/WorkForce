"""The plain-text conventions agents use to report back, and their parsers."""

import re
from dataclasses import dataclass
from typing import Literal, TypeVar

from pydantic import BaseModel, ValidationError

QUESTION_PREFIX = "QUESTION:"
NOTE_PREFIX = "NOTE:"
TEAM_NOTE_PREFIX = "TEAM NOTE:"
APPROVE = "APPROVE"
CHANGES_PREFIX = "CHANGES:"
ANSWER_PREFIX = "ANSWER:"
ESCALATE_PREFIX = "ESCALATE"

M = TypeVar("M", bound=BaseModel)


class ProtocolError(ValueError):
    """An agent's reply did not follow the format it was asked for."""


@dataclass(frozen=True)
class Notes:
    agent: list[str]
    team: list[str]


_DECORATION = "*_#>`- \t"
"""Markdown that agents wrap markers in, such as ``**APPROVE**`` or ``- NOTE:``."""


def _plain(line: str) -> str:
    """A line with any leading Markdown decoration removed."""
    return line.strip().lstrip(_DECORATION)


def split_notes(text: str) -> tuple[str, Notes]:
    """Separate ``NOTE:`` and ``TEAM NOTE:`` lines from the rest of a reply."""
    body: list[str] = []
    notes = Notes(agent=[], team=[])
    for line in text.splitlines():
        plain = _plain(line)
        if plain.startswith(TEAM_NOTE_PREFIX):
            notes.team.append(plain.removeprefix(TEAM_NOTE_PREFIX).strip(_DECORATION))
        elif plain.startswith(NOTE_PREFIX):
            notes.agent.append(plain.removeprefix(NOTE_PREFIX).strip(_DECORATION))
        else:
            body.append(line)
    return "\n".join(body).strip(), notes


def _from_marker(text: str, *markers: str) -> tuple[str, str] | None:
    """Find the first line starting with a marker; return it and everything after it.

    Agents sometimes add a sentence before the marker or wrap it in Markdown
    (``**APPROVE**``), so neither stops it being recognised.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        plain = _plain(line)
        for marker in markers:
            if plain.startswith(marker):
                # Drop the rest of the marker word too, as in APPROVED or ESCALATED.
                first = re.sub(r"^[A-Z]*", "", plain.removeprefix(marker)).lstrip(":*_`.,! ")
                rest = "\n".join([first, *lines[index + 1 :]])
                return marker, rest.strip()
    return None


def extract_question(text: str) -> str | None:
    found = _from_marker(text, QUESTION_PREFIX)
    return found[1] if found else None


@dataclass(frozen=True)
class Verdict:
    approved: bool
    feedback: str = ""


def parse_verdict(text: str) -> Verdict:
    found = _from_marker(text, CHANGES_PREFIX, APPROVE)
    if found is None:
        raise ProtocolError(f"Expected {APPROVE} or {CHANGES_PREFIX} but got: {text.strip()[:200]}")
    marker, rest = found
    return Verdict(approved=marker == APPROVE, feedback=rest)


@dataclass(frozen=True)
class Reply:
    kind: Literal["answer", "escalate"]
    text: str


def parse_reply(text: str) -> Reply:
    found = _from_marker(text, ANSWER_PREFIX, ESCALATE_PREFIX)
    if found is None:
        raise ProtocolError(
            f"Expected {ANSWER_PREFIX} or {ESCALATE_PREFIX} but got: {text.strip()[:200]}"
        )
    marker, rest = found
    return Reply("answer" if marker == ANSWER_PREFIX else "escalate", rest)


class PlannedTask(BaseModel):
    title: str
    description: str
    assignee: str


class LeadPlan(BaseModel):
    tasks: list[PlannedTask] = []
    question: str | None = None


class Assignment(BaseModel):
    team: str
    brief: str


class CaptainPlan(BaseModel):
    assignments: list[Assignment] = []
    question: str | None = None


def parse_json(text: str, model: type[M]) -> M:
    """Validate the JSON object in a reply, ignoring any prose or code fence around it."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ProtocolError(f"Expected a JSON object but got: {text.strip()[:200]}")
    try:
        return model.model_validate_json(text[start : end + 1])
    except ValidationError as exc:
        raise ProtocolError(f"The JSON did not match the expected shape: {exc}") from exc
