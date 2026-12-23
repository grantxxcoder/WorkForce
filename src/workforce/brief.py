"""The morning brief: what the last day amounted to, gathered by code.

Code collects the facts and lays out the report. The Captain is asked for one thing only:
the five points most worth the owner's attention.
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from fpdf import FPDF
from sqlmodel import Session, col, func, select

from workforce.board.service import Board
from workforce.labels import agent_label
from workforce.models import (
    Highlight,
    Incident,
    RunJob,
    RunStatus,
    Task,
    TaskStatus,
    Team,
    Transcript,
)
from workforce.owner import OwnerDesk

MAX_BULLETS = 5
_WORKING = (
    TaskStatus.IN_PROGRESS, TaskStatus.IN_QA, TaskStatus.IN_LEAD_REVIEW, TaskStatus.IN_STEP,
    TaskStatus.READY,
)  # fmt: skip
_INK = (28, 32, 44)
_MUTED = (96, 102, 116)
_DONE = (26, 127, 84)
_ACCENT = (232, 170, 20)
_WASH = (255, 247, 214)  # the highlighter behind the summary
_BAND = (24, 28, 40)


@dataclass(frozen=True)
class Facts:
    """Everything the brief can say. Each line is already plain words."""

    since: datetime
    worth_knowing: list[str] = field(default_factory=list)  # findings, choices and reasons
    needs_you: list[str] = field(default_factory=list)
    # What was completed, as a checklist: team -> (what, a one-line summary of the result).
    completed: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    under_way: list[str] = field(default_factory=list)
    experiments: list[str] = field(default_factory=list)
    training: list[str] = field(default_factory=list)
    spend: list[str] = field(default_factory=list)

    @property
    def finished(self) -> list[str]:
        return [
            f"{title} ({team}): {summary}"
            for team, done in self.completed.items()
            for title, summary in done
        ]

    @property
    def quiet(self) -> bool:
        """Nothing happened and nothing is waiting: not worth a report or a model call."""
        told = (self.worth_knowing, self.needs_you, self.finished, self.experiments, self.training)
        return not any(told)

    def as_text(self) -> str:
        parts = [
            ("Worth knowing (findings, choices and their reasons)", self.worth_knowing),
            ("Needs him", self.needs_you),
            ("Completed", self.finished),
            ("Under way", self.under_way),
            ("Experiments", self.experiments),
            ("Training", self.training),
            ("Spend", self.spend),
        ]
        told = [(title, lines) for title, lines in parts if lines]
        return "\n\n".join(
            f"{title}:\n" + "\n".join(f"- {line}" for line in lines) for title, lines in told
        )


def short(text: str, most: int = 150) -> str:
    """The first sentence of a summary, cut to a line: what was done, without the detail."""
    first = " ".join(text.split()).split(". ")[0].strip()
    if not first:
        return ""
    first = first if first.endswith((".", "!", "?")) else f"{first}."
    return first if len(first) <= most else first[: most - 3].rstrip() + "..."


def _span(seconds: float) -> str:
    return f"{round(seconds)} s" if seconds < 90 else f"{round(seconds / 60)} min"


def gather(session: Session, since: datetime, *, monthly_cap_usd: float = 0.0) -> Facts:
    """What happened since ``since`` and what is waiting now."""
    facts = Facts(since=since)
    teams = {team.id: team.name for team in session.exec(select(Team))}
    for note in session.exec(
        select(Highlight).where(col(Highlight.created_at) >= since).order_by(col(Highlight.id))
    ):
        facts.worth_knowing.append(f"{agent_label(session, note.agent_id)}: {note.text}")

    inbox = OwnerDesk(session).inbox()
    for question in inbox.questions:
        asker = agent_label(session, question.asker_id)
        facts.needs_you.append(f"A decision for {asker} (question {question.id}): {question.text}")
    for task in inbox.awaiting_signoff:
        facts.needs_you.append(f"Your sign-off on task {task.id}: {task.title}")
    for task in inbox.blocked:
        facts.needs_you.append(f"Task {task.id} ({task.title}) has stopped: {task.blocked_reason}")

    board = Board(session)
    recent = session.exec(
        select(Task).where(col(Task.updated_at) >= since).order_by(col(Task.id))
    ).all()
    for task in recent:
        team = teams.get(task.team_id, "")
        if task.status is TaskStatus.DONE:
            facts.completed.setdefault(team or "No team", []).append(
                (task.title, short(task.summary) or "Merged.")
            )
    for status in _WORKING:
        for task in board.with_status(status):
            facts.under_way.append(f"{task.title} ({teams.get(task.team_id, '')})")

    runs = session.exec(
        select(RunJob)
        .where(RunJob.kind == "experiment", col(RunJob.finished_at) >= since)
        .order_by(col(RunJob.id))
    ).all()
    for job in runs:
        who = agent_label(session, job.agent_id) if job.agent_id else "nobody"
        if job.status is RunStatus.DONE:
            result = "passed" if job.exit_code == 0 else f"failed (exit code {job.exit_code})"
            last = (job.output.strip().splitlines() or [""])[-1][:160]
            facts.experiments.append(
                f"{job.name} for {who}: {result} in {_span(job.seconds)}. {last}".strip()
            )
        else:
            facts.experiments.append(f"{job.name} for {who}: {job.status.value}. {job.detail}")

    for incident in session.exec(
        select(Incident).where(col(Incident.created_at) >= since).order_by(col(Incident.id))
    ):
        facts.training.append(
            f"{incident.agent_label} ({incident.kind}): {incident.detail[:200]} "
            f"[{incident.status.value}]"
        )

    day = session.exec(
        select(func.sum(Transcript.cost_usd)).where(col(Transcript.created_at) >= since)
    ).one()
    month_start = since.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = session.exec(
        select(func.sum(Transcript.cost_usd)).where(col(Transcript.created_at) >= month_start)
    ).one()
    facts.spend.append(f"Since the last brief: {day or 0:.2f} USD")
    cap = f" of a {monthly_cap_usd:.0f} USD cap" if monthly_cap_usd else ""
    facts.spend.append(f"This month so far: {month or 0:.2f} USD{cap}")
    return facts


def fallback_bullets(facts: Facts) -> list[str]:
    """Five points chosen by rule, for when the Captain cannot be asked."""
    chosen = [*facts.needs_you, *facts.worth_knowing, *facts.experiments, *facts.finished]
    return chosen[:MAX_BULLETS]


def chat_text(owner: str, bullets: list[str], *, attached: bool) -> str:
    greeting = f"Good morning, {owner}." if owner else "Good morning."
    points = "\n".join(f"- {bullet}" for bullet in bullets)
    tail = "\nThe full brief is attached if you want it." if attached else ""
    return f"{greeting}\n{points}{tail}"


QUIET = "A quiet day: nothing finished, nothing learned worth passing on, and nothing needs you."


def _plain(text: str) -> str:
    """The report's built-in font knows Western European letters only."""
    swaps = {
        0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-",
        0x2026: "...", 0x2022: "-", 0x00A0: " ", 0x202F: " ",
    }  # fmt: skip
    text = text.translate(swaps)
    return text.encode("latin-1", "replace").decode("latin-1")


def render_pdf(path: Path, *, title: str, date: str, bullets: list[str], facts: Facts) -> Path:
    """Lay the brief out: the five points highlighted at the top, the detail below."""
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.set_margins(18, 16, 18)
    pdf.add_page()
    width = pdf.w - 36

    pdf.set_fill_color(*_BAND)
    pdf.rect(0, 0, pdf.w, 30, style="F")
    pdf.set_xy(18, 8)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(width, 8, _plain(title), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(200, 205, 218)
    source = "gathered from the board, the run queue and what agents flagged"
    pdf.cell(width, 6, _plain(f"{date}  |  {source}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_y(38)

    # The summary, on a highlighter wash with an accent bar down its left edge.
    top = pdf.get_y()
    pdf.set_x(24)
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(*_INK)
    pdf.set_fill_color(*_WASH)
    pdf.cell(width - 6, 9, "The points that matter", fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    for number, bullet in enumerate(bullets, start=1):
        pdf.set_x(24)
        pdf.multi_cell(
            width - 6,
            6.5,
            _plain(f"{number}.  {bullet}"),
            fill=True,
            align="L",
            new_x="LMARGIN",
            new_y="NEXT",
        )
    pdf.set_x(24)
    pdf.cell(width - 6, 3, "", fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.set_fill_color(*_ACCENT)
    pdf.rect(18, top, 2.5, pdf.get_y() - top, style="F")
    pdf.ln(6)

    def heading(text: str) -> None:
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(*_INK)
        pdf.cell(width, 8, _plain(text), new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(*_ACCENT)
        pdf.line(18, pdf.get_y(), 18 + width, pdf.get_y())
        pdf.ln(2)

    def listed(title: str, lines: list[str]) -> None:
        if not lines:
            return
        heading(title)
        pdf.set_font("Helvetica", "", 10)
        pdf.set_text_color(*_INK)
        for line in lines:
            pdf.set_x(21)
            pdf.multi_cell(
                width - 3, 5.5, _plain(f"-  {line}"), align="L", new_x="LMARGIN", new_y="NEXT"
            )
            pdf.ln(0.8)
        pdf.ln(3)

    def ticked(title: str, summary: str) -> None:
        """One completed item: a ticked box, what it was, and what came of it."""
        if pdf.get_y() > pdf.h - 30:
            pdf.add_page()
        x, y = 22.0, pdf.get_y() + 1.1
        pdf.set_draw_color(*_DONE)
        pdf.set_line_width(0.35)
        pdf.rect(x, y, 3.2, 3.2)
        pdf.line(x + 0.6, y + 1.7, x + 1.3, y + 2.5)
        pdf.line(x + 1.3, y + 2.5, x + 2.7, y + 0.7)
        pdf.set_line_width(0.2)
        pdf.set_x(28)
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(*_INK)
        pdf.multi_cell(width - 10, 5.5, _plain(title), align="L", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(28)
        pdf.set_font("Helvetica", "", 9.5)
        pdf.set_text_color(*_MUTED)
        pdf.multi_cell(width - 10, 5, _plain(summary), align="L", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1.6)

    listed("Needs you", facts.needs_you)
    if facts.completed:
        total = sum(len(done) for done in facts.completed.values())
        heading(f"Completed  ({total})")
        for team, done in facts.completed.items():
            pdf.set_x(21)
            pdf.set_font("Helvetica", "B", 10)
            pdf.set_text_color(*_DONE)
            pdf.cell(
                width, 6, _plain(f"{team}  -  {len(done)} done"), new_x="LMARGIN", new_y="NEXT"
            )
            for title, summary in done:
                ticked(title, summary)
            pdf.ln(1)
        pdf.ln(2)
    listed("Worth knowing", facts.worth_knowing)
    listed("Experiments", facts.experiments)
    listed("Under way", facts.under_way)
    listed("Training", facts.training)
    listed("Spend", facts.spend)
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path
