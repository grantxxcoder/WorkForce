"""Once every task of a brief is signed off, build its slides and email them to the owner."""

import logging
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, col, func, select

from workforce.db import session_scope
from workforce.delivery import deck as decks
from workforce.delivery.mail import Mailer, MailError
from workforce.models import (
    Brief,
    Delivery,
    PlanStatus,
    Project,
    Task,
    TaskStatus,
    Team,
    Transcript,
)
from workforce.workflows.base import Job, Staff

log = logging.getLogger(__name__)
DEFAULT_SLIDES = "deck/*.md"
_FINISHED = (TaskStatus.DONE, TaskStatus.CANCELLED)


@dataclass(frozen=True)
class _Order:
    project: Project
    slides: str
    email_to: str
    cost_usd: float
    runs: int


class Delivering:
    def __init__(
        self, engine: Engine, staff: Staff, *, mailer: Mailer | None, out_dir: Path
    ) -> None:
        self._engine = engine
        self._staff = staff
        self._mailer = mailer
        self._out_dir = out_dir

    def pending(self, session: Session) -> list[Job]:
        delivered = select(Delivery.brief_id)
        briefs = session.exec(
            select(Brief, Project)
            .join(Team, col(Team.id) == col(Brief.team_id))
            .join(Project, col(Project.id) == col(Team.project_id))
            .where(Brief.status == PlanStatus.PLANNED, col(Brief.id).not_in(delivered))
            .order_by(col(Brief.id))
        ).all()
        jobs = []
        for brief, project in briefs:
            if brief.id is None or not project.deliver:
                continue
            states = session.exec(select(Task.status).where(Task.brief_id == brief.id)).all()
            if TaskStatus.DONE in states and all(state in _FINISHED for state in states):
                jobs.append(Job(f"deliver:{brief.id}", None, partial(self.run, brief.id)))
        return jobs

    def run(self, brief_id: int) -> None:
        """Never raises: what went wrong is recorded and the owner is told."""
        with session_scope(self._engine) as session:
            order = _order(session, brief_id)
        record = Delivery(
            brief_id=brief_id, sent_to=order.email_to, cost_usd=order.cost_usd, runs=order.runs
        )
        try:
            self._deliver(order, record)
        except Exception as exc:
            log.warning("Brief %s could not be delivered: %s", brief_id, exc)
            record.sent, record.detail = False, f"{type(exc).__name__}: {exc}"[:500]
        with session_scope(self._engine) as session:
            session.add(record)

    def _deliver(self, order: _Order, record: Delivery) -> None:
        deps, project = self._staff.deps, order.project
        clone = deps.git.sync_clone(
            project.repo_owner, project.repo_name, token=deps.tokens.token()
        )
        ref = f"origin/{project.default_branch}"
        names = sorted(n for n in deps.git.files_at(clone, ref) if fnmatchcase(n, order.slides))
        deck = decks.parse([(name, deps.git.read_at(clone, ref, name)) for name in names])
        record.title, record.slides = deck.title, len(deck.slides)
        stem = re.sub(r"[^A-Za-z0-9]+", "-", deck.title).strip("-")[:60] or "presentation"
        slides = decks.build(deck, self._out_dir / f"{stem}-{record.brief_id}.pptx")
        notes = slides.with_name(f"{slides.stem}-speaker-notes.txt")
        notes.write_text(decks.notes_document(deck))
        record.file = str(slides)
        if deck.without_notes:
            record.detail = f"{deck.without_notes} slide(s) have no speaker notes."
        if self._mailer is None or not order.email_to:
            record.detail = f"Saved only: no mail account is set up. {record.detail}".strip()
            return
        body = (
            f"Your presentation is attached: {len(deck.slides)} slides, with speaker notes "
            "inside the file and as a separate document.\n\n"
            f"Agent runs: {order.runs}. Cost: ${order.cost_usd:.2f}.\n"
        )
        try:
            self._mailer.send(
                to=order.email_to,
                subject=f"Your presentation: {deck.title}",
                body=body,
                attachments=[slides, notes],
            )
        except MailError as exc:
            record.detail = f"Built and saved, but the email failed. {exc}"[:500]
            return
        record.sent = True


def _order(session: Session, brief_id: int) -> _Order:
    brief = session.get_one(Brief, brief_id)
    project = session.get_one(Project, session.get_one(Team, brief.team_id).project_id)
    tasks = session.exec(select(Task.id).where(Task.brief_id == brief_id)).all()
    about = [f"brief:{brief_id}", *(f"{kind}:{t}" for t in tasks for kind in _JOB_KINDS)]
    if brief.directive_id is not None:
        about.append(f"directive:{brief.directive_id}")
    cost, runs = session.exec(
        select(func.coalesce(func.sum(Transcript.cost_usd), 0.0), func.count()).where(
            col(Transcript.about).in_(about)
        )
    ).one()
    session.expunge(project)
    return _Order(
        project,
        project.deliver.get("slides", DEFAULT_SLIDES),
        project.deliver.get("email_to", ""),
        float(cost),
        int(runs),
    )


_JOB_KINDS = ("task", "qa", "approval")
