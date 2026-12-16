"""The Archivist's sweep of the binder: when asked for, and daily if the owner turned that on.

Code decides what needs doing (missing sections, sections whose code changed), checks
everything the Archivist writes against the rules, records the review, builds the PDF
and opens one pull request. The Captain then tells the owner it is done.
"""

import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.agents.prompts import binder_prompt
from workforce.agents.protocol import BinderReport
from workforce.agents.runner import AgentRequest
from workforce.db import session_scope
from workforce.manual.binder import (
    OUTPUT,
    OutOfBadgersError,
    Report,
    assign_badgers,
    build,
    check,
    mark_reviewed,
    missing,
)
from workforce.manual.sections import SectionError, load, problems
from workforce.manual.stale import changes_since, head
from workforce.models import Agent, AgentKind, Notification, Project, Setting, utcnow
from workforce.workflows.base import Actor, Job, Staff, load_actor, slug

log = logging.getLogger(__name__)
_LAST = "binder_sweep_last"  # the day of the latest sweep
_WANTED = "binder_sweep_wanted"  # set when the owner asks for one now
SECTIONS = "manual/sections/"
_BRANCHES = "wf/archivist/binder-"
_TOOLS = ("Read", "Glob", "Grep", "Edit", "Write")  # whatever the role says, nothing more


def ask_for_one_now(session: Session) -> None:
    session.merge(Setting(key=_WANTED, value="yes"))


@dataclass(frozen=True)
class _Item:
    file: str  # relative to the repository
    title: str
    job: str


@dataclass
class _Outcome:
    done: list[str]
    refused: list[str]
    questions: list[str]


class Binder:
    def __init__(
        self,
        engine: Engine,
        staff: Staff,
        *,
        at: time,
        timezone: str,
        out_dir: Path,
        max_sections: int = 15,
        daily: bool = True,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine, self._staff, self._out, self._daily = engine, staff, out_dir, daily
        self._at, self._zone, self._max, self._clock = at, ZoneInfo(timezone), max_sections, clock

    def pending(self, session: Session) -> list[Job]:
        archivist = _archivist(session)
        if archivist is None:
            return []
        local = self._clock().astimezone(self._zone)
        today = local.date().isoformat()
        asked = session.get(Setting, _WANTED) is not None
        last = session.get(Setting, _LAST)
        due = self._daily and local.time() >= self._at and (last is None or last.value != today)
        if not (due or asked):
            return []
        return [Job(f"binder:{today}", archivist.id, partial(self.run, today))]

    def run(self, today: str) -> None:
        """Never raises, and never sweeps the same day twice unless asked."""
        with session_scope(self._engine) as session:
            asked = session.get(Setting, _WANTED)
            if asked is not None:
                session.delete(asked)
            session.merge(Setting(key=_LAST, value=today))
            archivist = _archivist(session)
            if archivist is None or archivist.id is None:
                return
            actor = load_actor(session, archivist.id)
            projects = list(session.exec(select(Project).order_by(col(Project.id))))
        notes, attachment = [], ""
        for project in projects:
            try:
                note, pdf = self._sweep(project, actor, date.fromisoformat(today))
            except Exception as exc:
                log.exception("The binder sweep of %s failed", project.name)
                note, pdf = f"{project.name}: the sweep failed ({exc}).", ""
            if note:
                notes.append(note)
            attachment = attachment or pdf
        if notes:
            text = "The binder sweep is done.\n" + "\n".join(f"- {n}" for n in notes)
            with session_scope(self._engine) as session:
                key = f"binder:{today}:{self._clock().isoformat()}"
                session.add(Notification(dedupe_key=key, text=text, attachment=attachment))

    def _sweep(self, project: Project, actor: Actor, today: date) -> tuple[str, str]:
        deps = self._staff.deps
        clone = deps.git.sync_clone(
            project.repo_owner, project.repo_name, token=deps.tokens.token()
        )
        stamp = self._clock().strftime("%H%M")
        branch = f"{_BRANCHES}{today.isoformat()}-{stamp}"
        worktree = deps.git.add_worktree(
            clone,
            name=f"archivist/binder-{project.id}-{stamp}",
            branch=branch,
            start_point=f"origin/{project.default_branch}",
        )
        try:
            if not (worktree / SECTIONS).is_dir():
                return "", ""  # this project keeps no binder
            waiting = deps.github.open_pull_request_from(
                owner=project.repo_owner, repo=project.repo_name, prefix=_BRANCHES
            )
            if waiting:
                # Writing again before it is merged would only write the same sections twice.
                return (
                    f"{project.name}: the last sweep's pull request is still waiting for you, "
                    f"so nothing new was written: {waiting}",
                    "",
                )
            reports = check(worktree)
            items = _to_do(worktree, reports)
            if not items:
                return f"{project.name}: all {len(reports)} sections match the code.", ""
            shown = items[: self._max]
            outcome = self._write_all(actor, worktree, shown, today)
            later = len(items) - len(shown)
            tail = f" {later} more next time." if later else ""
            if not outcome.done:
                deps.git.discard_changes(worktree)
                return _summary(project.name, outcome, "", "") + tail, ""
            extra, pdf = self._finish(worktree, today, project)
            deps.git.commit_all(
                worktree,
                message=f"Binder: {len(outcome.done)} sections ({today.isoformat()})",
                author=actor.label,
                email=f"{slug(actor.agent.name)}@workforce.invalid",
            )
            deps.git.push(worktree, branch, token=deps.tokens.token())
            pr_url = deps.github.open_pull_request(
                owner=project.repo_owner,
                repo=project.repo_name,
                head=branch,
                base=project.default_branch,
                title=f"Binder: {len(outcome.done)} sections brought up to date",
                body="The Archivist's sweep. Every section was checked by code against "
                "manual/RULES.md.\n\n" + "\n".join(f"- {line}" for line in outcome.done),
            )
            return _summary(project.name, outcome, pr_url, extra) + tail, pdf
        finally:
            deps.git.remove_worktree(clone, worktree)

    def _write_all(self, actor: Actor, root: Path, items: list[_Item], today: date) -> _Outcome:
        rules = (root / "manual" / "RULES.md").read_text()
        example_path = root / SECTIONS / "02-roles.toml"
        example = example_path.read_text() if example_path.exists() else ""
        commit = head(root)
        outcome = _Outcome([], [], [])
        for item in items:
            verdict, text = self._write(actor, root, item, rules, example, commit, today)
            {"done": outcome.done, "refused": outcome.refused, "unsure": outcome.questions}[
                verdict
            ].append(f"{item.title}: {text}")
        return outcome

    def _write(
        self,
        actor: Actor,
        root: Path,
        item: _Item,
        rules: str,
        example: str,
        commit: str,
        today: date,
    ) -> tuple[str, str]:
        """One section, with one chance to fix what the rules refuse."""
        git = self._staff.deps.git
        found: list[str] = []
        for _ in range(2):
            prompt = binder_prompt(
                rules=rules, example=example, job=item.job, file=item.file,
                commit=commit, today=today.isoformat(), problems=found,
            )  # fmt: skip
            run = self._staff.run(
                actor,
                AgentRequest(
                    agent=actor.agent.name,
                    system_prompt=self._staff.system_prompt(actor),
                    prompt=prompt,
                    worktree=root,
                    allowed_tools=[t for t in actor.role.allowed_tools if t in _TOOLS],
                    write_scope=[f"{SECTIONS}*"],
                    model=actor.agent.model_under(actor.role),
                    max_turns=actor.role.max_turns,
                    budget_usd=actor.role.task_budget_usd,
                    reply_model=BinderReport,
                ),
                BinderReport,
                about=f"binder:{item.file}",
            )
            report = run.reply
            if report is None:
                git.discard_changes(root)
                return "refused", f"the Archivist stopped: {run.outcome.summary[:200]}"
            if report.status == "unsure":
                git.discard_changes(root)
                return "unsure", report.question or report.summary
            found = _check_written(root, item, git.changed_files(root))
            if not found:
                mark_reviewed(root / item.file, commit, today)
                git.commit_all(
                    root,
                    message=f"Binder: {item.title}",
                    author=actor.label,
                    email=f"{slug(actor.agent.name)}@workforce.invalid",
                )
                return "done", report.summary
        git.discard_changes(root)
        return "refused", "still broke the rules after one fix: " + "; ".join(found)

    def _finish(self, root: Path, today: date, project: Project) -> tuple[str, str]:
        """Badgers and the PDF, by code. Returns a note for the owner and the PDF's path."""
        try:
            assign_badgers(root, check(root))
        except OutOfBadgersError:
            return "No badger medallions are left: new engravings are needed.", ""
        try:
            built = build(root, today=today)
        except Exception as exc:
            log.exception("The binder PDF could not be built")
            return f"The PDF could not be built: {exc}", ""
        self._out.mkdir(parents=True, exist_ok=True)
        kept = self._out / f"{project.name} {OUTPUT.name}"
        shutil.copyfile(built, kept)
        return "", str(kept)


def _archivist(session: Session) -> Agent | None:
    return session.exec(select(Agent).where(Agent.kind == AgentKind.ARCHIVIST)).first()


def _to_do(root: Path, reports: list[Report]) -> list[_Item]:
    """Missing sections first, then the ones whose code changed."""
    items = [
        _Item(
            f"{SECTIONS}{p.number:02}-{slug(p.title)}.toml",
            f"{p.number:02} {p.title}",
            f'Write binder section {p.number:02}, "{p.title}" (group: {p.group}). It does not '
            "exist yet: read the code for this part of the company and write it from scratch, "
            f"with number = {p.number}.",
        )
        for p in missing(root, reports)
    ]
    for report in reports:
        if report.fresh.current:
            continue
        s = report.section
        items.append(
            _Item(
                str(report.path.relative_to(root)),
                f"{s.number:02} {s.title}",
                f'Revisit binder section {s.number:02}, "{s.title}". The code it covers '
                "changed since it was last reviewed. Change only what is no longer true and "
                "add what is new.\n\n<changes>\n" + changes_since(root, s) + "\n</changes>",
            )
        )
    return items


def _check_written(root: Path, item: _Item, changed: list[str]) -> list[str]:
    outside = [path for path in changed if not path.startswith(SECTIONS)]
    if outside:
        return [f"Only section files may change; you also changed {', '.join(outside)}"]
    path = root / item.file
    if not path.exists():
        return [f"{item.file} was not written"]
    try:
        section = load(path)
    except SectionError as exc:
        return [str(exc)]
    return problems(section, root)


def _summary(name: str, outcome: _Outcome, pr_url: str, extra: str) -> str:
    parts = [f"{name}: {len(outcome.done)} sections written or brought up to date"]
    if pr_url:
        parts.append(f"for you to merge: {pr_url}")
    if outcome.refused:
        parts.append(f"{len(outcome.refused)} set aside ({'; '.join(outcome.refused)})")
    if outcome.questions:
        parts.append(f"questions for you: {'; '.join(outcome.questions)}")
    if extra:
        parts.append(extra)
    return ". ".join(parts) + "."
