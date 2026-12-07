"""The shape of one binder section, and the rules a section must keep.

A section is a TOML file in ``manual/sections``. The Archivist writes it; code checks
it here and refuses anything that breaks a rule, saying which rule in plain words.
"""

import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

COLOURS = {
    "sage": "#A7B08A",
    "olive": "#5A6048",
    "clay": "#B86B3F",
    "amber": "#C48B2B",
    "moss": "#3E4433",
    "rust": "#8E3B1A",
    "bone": "#E4DEC7",
}
DARK = {"olive", "moss", "rust", "clay"}  # tabs on these colours get light text

# Limits that keep the binder concise. Words are counted the plain way.
LIMITS = {"about": 130, "intro": 70, "quick": 22, "item": 30, "title": 8, "strap": 22}
_PR_NUMBER = re.compile(r"(?i)\b(?:PR|pull request)\s*#?\d+|#\d{2,}\b")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(_Strict):
    title: str
    text: str


class Use(_Strict):
    how: str  # a command, a click path or a file
    does: str


class Revisit(_Strict):
    tag: Literal["planned", "revisit"]
    text: str


class Text(_Strict):
    kind: Literal["text"]
    heading: str
    intro: str
    text: str = ""


class Figure(_Strict):
    kind: Literal["figure"]
    heading: str
    intro: str
    figure: str  # a file in manual/figures
    caption: str = ""


class Table(_Strict):
    kind: Literal["table"]
    heading: str
    intro: str
    columns: list[str]
    rows: list[list[str]]
    key: str = ""  # one line under the table explaining any symbols


class Items(_Strict):
    kind: Literal["list"]
    heading: str
    intro: str
    items: list[str]


class Steps(_Strict):
    kind: Literal["steps"]
    heading: str
    intro: str
    steps: list[Step] = Field(min_length=2, max_length=5)


class Code(_Strict):
    kind: Literal["code"]
    heading: str
    intro: str
    code: str
    notes: list[str] = []  # numbered notes; mark the lines they explain with (1), (2)...


Part = Annotated[Text | Figure | Table | Items | Steps | Code, Field(discriminator="kind")]


class Section(_Strict):
    number: int = Field(ge=1, le=99)
    title: str
    strap: str
    group: str
    colour: str
    badger: str = ""  # a medallion in manual/badgers; empty: code picks the next unused one
    covers: list[str] = Field(min_length=1)
    reviewed: date
    reviewed_at: str  # the commit the section was last checked against
    about: str
    quick: list[str] = Field(min_length=3, max_length=3)
    parts: list[Part] = Field(min_length=1)
    done: list[str] = Field(min_length=1)
    use: list[Use] = Field(min_length=1)
    revisit: list[Revisit] = []


def words(text: str) -> int:
    return len(text.split())


def problems(section: Section, root: Path) -> list[str]:
    """Every rule the section breaks; empty when it may go in the binder."""
    found: list[str] = []

    def limit(what: str, text: str, kind: str) -> None:
        if words(text) > LIMITS[kind]:
            found.append(f"{what} is {words(text)} words; keep it to {LIMITS[kind]}")

    limit("The title", section.title, "title")
    limit("The strap line", section.strap, "strap")
    limit("About", section.about, "about")
    for index, line in enumerate(section.quick, 1):
        limit(f"Quick card line {index}", line, "quick")
    if section.colour not in COLOURS:
        found.append(f"Colour {section.colour!r} is not one of: {', '.join(COLOURS)}")
    headings = [part.heading for part in section.parts]
    for heading in {h for h in headings if headings.count(h) > 1}:
        found.append(f"The heading {heading!r} is used twice")
    for part in section.parts:
        if not part.intro.strip():
            found.append(f"{part.heading!r} needs a short explanation under its heading")
        limit(f"The explanation under {part.heading!r}", part.intro, "intro")
        if isinstance(part, Figure) and not (root / "manual" / "figures" / part.figure).exists():
            found.append(f"{part.heading!r} shows {part.figure}, which is not in manual/figures")
        if isinstance(part, Table):
            for row in part.rows:
                if len(row) != len(part.columns):
                    found.append(
                        f"A row of {part.heading!r} has {len(row)} cells, not {len(part.columns)}"
                    )
    for line in [*section.done, *(r.text for r in section.revisit)]:
        limit(f"The line {line[:30]!r}...", line, "item")
    for path in section.covers:
        if not any(root.glob(path)):
            found.append(f"It covers {path}, which does not exist")
    for text in _all_text(section):
        if _PR_NUMBER.search(text):
            found.append(f"Drop pull request numbers: {_PR_NUMBER.search(text).group(0)!r}")  # type: ignore[union-attr]
    return found


def _all_text(section: Section) -> list[str]:
    texts = [section.title, section.strap, section.about, *section.quick, *section.done]
    texts += [u.does for u in section.use] + [r.text for r in section.revisit]
    for part in section.parts:
        texts += [part.heading, part.intro]
        texts += [value for value in part.model_dump().values() if isinstance(value, str)]
    return texts


class SectionError(ValueError):
    """A section file that cannot be read as a section at all."""


def load(path: Path) -> Section:
    try:
        return Section.model_validate(tomllib.loads(path.read_text()))
    except tomllib.TOMLDecodeError as exc:
        raise SectionError(f"{path.name} is not valid TOML: {exc}") from exc
    except ValidationError as exc:
        lines = [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in exc.errors()]
        if any(
            err["type"] == "extra_forbidden" and err["loc"][0] == "parts" for err in exc.errors()
        ):
            lines.append(
                "Hint: plain fields (like done) must come before the first [[parts]];"
                " anything after a [[...]] header belongs to that table"
            )
        raise SectionError(
            f"{path.name} does not have the shape of a section:\n" + "\n".join(lines)
        ) from exc


def load_all(root: Path) -> list[tuple[Path, Section]]:
    folder = root / "manual" / "sections"
    loaded = [(path, load(path)) for path in sorted(folder.glob("*.toml"))]
    return sorted(loaded, key=lambda pair: pair[1].number)
