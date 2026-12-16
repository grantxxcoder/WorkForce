"""Check and build the whole binder from a repository's ``manual`` folder."""

import re
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from workforce.manual import badgers, render
from workforce.manual.sections import Section, SectionError, load_all, problems
from workforce.manual.stale import Freshness, freshness

OUTPUT = Path("manual") / "WorkForce Binder.pdf"


class OutOfBadgersError(Exception):
    """Every medallion is taken: the owner is asked for new engravings."""


@dataclass(frozen=True)
class Report:
    path: Path
    section: Section
    problems: list[str]
    fresh: Freshness


def check(root: Path) -> list[Report]:
    """Every section, what rules it breaks, and whether it still matches the code."""
    return [
        Report(path, section, problems(section, root), freshness(root, section))
        for path, section in load_all(root)
    ]


@dataclass(frozen=True)
class Planned:
    number: int
    title: str
    group: str


def missing(root: Path, reports: list[Report]) -> list[Planned]:
    """Sections ``manual/plan.toml`` asks for that have no file yet."""
    plan = root / "manual" / "plan.toml"
    if not plan.exists():
        return []
    have = {r.section.number for r in reports}
    wanted = [Planned(**row) for row in tomllib.loads(plan.read_text())["sections"]]
    return [p for p in wanted if p.number not in have]


def mark_reviewed(path: Path, commit: str, today: date) -> None:
    """Record that a section was checked against this commit today. Done by code."""
    text = path.read_text()
    text = re.sub(r"(?m)^reviewed_at\s*=.*$", f'reviewed_at = "{commit}"', text)
    text = re.sub(r"(?m)^reviewed\s*=.*$", f"reviewed = {today.isoformat()}", text)
    path.write_text(text)


def assign_badgers(root: Path, reports: list[Report]) -> list[str]:
    """Give each section without a medallion the next unused one, written into its file."""
    folder = root / "manual" / "badgers"
    taken = {r.section.badger for r in reports if r.section.badger}
    free = [stem for stem in badgers.available(folder) if stem not in taken]
    given = []
    for report in reports:
        if report.section.badger:
            continue
        if not free:
            raise OutOfBadgersError(f"No medallion left for section {report.section.number}")
        stem = free.pop(0)
        text = report.path.read_text()
        text = re.sub(r"(?m)^badger\s*=.*\n", "", text)
        text = re.sub(r"(?m)^(colour\s*=.*\n)", rf'\1badger = "{stem}"\n', text, count=1)
        report.path.write_text(text)
        report.section.badger = stem
        given.append(f"Section {report.section.number} gets badger {stem}")
    return given


def build(root: Path, *, today: date | None = None) -> Path:
    """Write the binder PDF. Refuses while any section breaks a rule."""
    reports = check(root)
    broken = [f"{r.path.name}: {p}" for r in reports for p in r.problems]
    if broken:
        raise SectionError("The binder was not built:\n" + "\n".join(broken))
    numbers = [r.section.number for r in reports]
    if len(set(numbers)) != len(numbers):
        raise SectionError("Two sections share a number")
    assign_badgers(root, reports)
    pages = [render.Page(r.section, r.section.badger, r.fresh) for r in reports]
    out = root / OUTPUT
    render.pdf(render.html(pages, root, built=today or date.today()), out)
    return out
