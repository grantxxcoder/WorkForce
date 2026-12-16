"""The morning brief: made by the clock, five points in chat, the full report attached."""

import json
from dataclasses import replace
from datetime import UTC, datetime, time
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, select

from tests.test_chat import ask_owner, make_task
from workforce import brief
from workforce.chat.commands import OwnerCommands
from workforce.config import Settings
from workforce.discord.client import DiscordClient
from workforce.github.client import GitHubClient
from workforce.models import Highlight, Notification, RunJob, RunStatus, Task
from workforce.models import TaskStatus as S
from workforce.workflows.morning import Morning

FINDING = "A causal encoder halves the delay for a small loss in quality, so I chose it."
POINTS = [
    "Lena needs your call on the sample rate before the team can go on.",
    "Ada chose the causal encoder: half the delay for a small loss in quality.",
]


@pytest.fixture
def mornings(harness, tmp_path):
    """A worker whose clock the test sets. Returns (set the time, the notifications)."""
    now = {"at": datetime(2026, 12, 7, 6, 30, tzinfo=UTC)}
    harness.staff.deps = replace(harness.staff.deps, owner_name="Grant", chat_model="cheap-model")
    harness.dispatcher._workflows.append(
        Morning(
            harness.engine,
            harness.staff,
            at=time(7, 0),
            timezone="Europe/London",
            briefs_dir=tmp_path / "briefs",
            monthly_cap_usd=100,
            clock=lambda: now["at"],
        )
    )

    def at(hour: int, minute: int = 0, day: int = 7) -> None:
        now["at"] = datetime(2026, 12, day, hour, minute, tzinfo=UTC)
        harness.drain()

    def sent() -> list[Notification]:
        with Session(harness.engine) as session:
            query = select(Notification).where(Notification.dedupe_key.startswith("morning:"))
            return list(session.exec(query.order_by(Notification.id)))

    return at, sent


def something_happened(harness, ids) -> int:
    question = ask_owner(harness.engine, ids)
    make_task(harness.engine, ids, status=S.AWAITING_SIGNOFF)
    with Session(harness.engine) as session:
        session.add(Highlight(agent_id=ids.ada, team_id=ids.alpha, about="task:1", text=FINDING))
        session.add(
            RunJob(project_id=1, agent_id=ids.ada, kind="experiment", name="python", key="k",
                   command="c", status=RunStatus.DONE, exit_code=0, seconds=660,
                   output="epoch 3\nsi_sdr=14.1 delay_ms=20", finished_at=datetime.now(UTC))
        )  # fmt: skip
        session.commit()
    return question


def test_at_seven_the_captain_picks_the_points_and_the_report_is_attached(harness, ids, mornings):
    at, sent = mornings
    question = something_happened(harness, ids)
    at(6, 59)
    assert sent() == [], "not before seven"

    harness.runner.script("Cap", json.dumps({"points": POINTS}))
    at(7, 1)
    (message,) = sent()
    assert message.text == (
        "Good morning, Grant.\n"
        f"- {POINTS[0]}\n- {POINTS[1]}\n"
        "The full brief is attached if you want it."
    )
    report = Path(message.attachment)
    assert report.name == "brief-2026-12-07.pdf" and report.read_bytes().startswith(b"%PDF")

    asked = harness.runner.requests_for("Cap")[0]
    assert asked.model == "cheap-model"
    assert f"- Engineer 1: {FINDING}" in asked.prompt, "what agents flagged leads the facts"
    assert f"A decision for Cap (Captain) (question {question})" in asked.prompt
    assert "Your sign-off on task 1: Add greeting" in asked.prompt
    assert "python for Engineer 1: passed in 11 min. si_sdr=14.1 delay_ms=20" in asked.prompt
    assert "at most five points" in asked.prompt and "chosen and why" in asked.prompt
    assert "Anything that needs him comes first." in asked.prompt

    at(9)
    at(23)
    assert len(sent()) == 1, "once a morning"
    harness.runner.script("Cap", json.dumps({"points": ["Still waiting on the sample rate."]}))
    at(7, 5, day=8)
    assert len(sent()) == 2, "and again the next day"


def test_a_quiet_day_costs_nothing_and_says_so(harness, mornings):
    at, sent = mornings
    at(7, 1)
    (message,) = sent()
    assert message.text.startswith("Good morning, Grant.\n- A quiet day:")
    assert message.attachment == "" and harness.runner.calls == [], "nobody was asked"


def test_if_the_captain_cannot_be_asked_the_first_few_facts_are_sent(harness, ids, mornings):
    at, sent = mornings
    something_happened(harness, ids)
    harness.runner.script("Cap", "{not json")
    at(7, 1)
    (message,) = sent()
    assert "- Your sign-off on task 1: Add greeting" in message.text
    assert f"- Engineer 1: {FINDING}" in message.text
    assert Path(message.attachment).is_file()


def test_a_brief_can_be_asked_for_at_any_time(harness, ids, mornings):
    at, sent = mornings
    something_happened(harness, ids)
    with Session(harness.engine) as session:
        said = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle("/morning")
        session.commit()
    assert said == "One brief coming up, covering everything since the last one."
    harness.runner.script("Cap", json.dumps({"points": POINTS}))
    at(3, 0)
    assert len(sent()) == 1 and sent()[0].urgent, "sent at once, whatever the hour"


def test_with_the_daily_brief_off_one_is_made_only_when_asked_for(harness, ids, mornings):
    at, sent = mornings
    harness.dispatcher._workflows[-1]._daily = False
    something_happened(harness, ids)
    at(7, 0)
    at(9, 0, day=8)
    assert sent() == [] and not harness.runner.calls, "no message and no agent run"
    with Session(harness.engine) as session:
        OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle("/morning")
        session.commit()
    harness.runner.script("Cap", json.dumps({"points": POINTS}))
    at(9, 5, day=8)
    assert len(sent()) == 1


def test_the_daily_brief_is_off_unless_turned_on():
    assert Settings().brief_daily is False


def test_the_report_puts_the_points_first_and_survives_odd_characters(tmp_path):
    dash, thin, left, right = chr(0x2013), chr(0x202F), chr(0x201C), chr(0x201D)
    facts = brief.Facts(
        since=datetime.now(UTC),
        worth_knowing=[f"Iris: refresh every 2{thin}s matters more than size {dash} test it"],
        needs_you=[f"Your sign-off on task 14: {left}Streaming front end{right}"],
        completed={
            "TSE Research": [("Add the causal encoder", "Added behind a flag; tests pass.")],
            "GymGrowth Dev": [("Fix the login page", "Merged.")],
        },
        spend=["Since the last brief: 3.42 USD"],
    )
    assert not facts.quiet
    assert facts.as_text().startswith("Worth knowing")
    made = brief.render_pdf(
        tmp_path / "b.pdf",
        title="WorkForce morning brief",
        date="Monday",
        bullets=POINTS,
        facts=facts,
    )
    assert made.stat().st_size > 1000
    assert brief.fallback_bullets(facts)[0].startswith("Your sign-off"), "what needs him leads"


def test_discord_sends_the_report_as_an_attachment(tmp_path):
    report = tmp_path / "brief-2026-12-07.pdf"
    report.write_bytes(b"%PDF-1.4 test")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["type"] = request.headers["content-type"]
        return httpx.Response(200, json={"id": "77"})

    client = DiscordClient(httpx.Client(transport=httpx.MockTransport(handler)), "token")
    assert client.send_file(5, "Good morning, Grant.", report) == 77
    assert seen["type"].startswith("multipart/form-data")
    assert b"brief-2026-12-07.pdf" in seen["body"] and b"%PDF-1.4 test" in seen["body"]
    assert b'{"content": "Good morning, Grant."}' in seen["body"]


def test_completed_work_is_a_checklist_by_team_with_one_line_summaries(harness, ids):
    long_summary = (
        "Added a causal encoder behind a flag. It also needed three helper functions, a "
        "new config entry and changes to the test fixtures, described at length here."
    )
    first = make_task(harness.engine, ids, status=S.DONE)
    make_task(harness.engine, ids, status=S.DONE)
    with Session(harness.engine) as session:
        done = session.get_one(Task, first)
        done.summary = long_summary
        session.add(done)
        session.commit()
        facts = brief.gather(session, datetime(2026, 1, 1, tzinfo=UTC))
    assert facts.completed == {
        "Alpha": [
            ("Add greeting", "Added a causal encoder behind a flag."),
            ("Add greeting", "Merged."),
        ]
    }
    assert "Completed:\n- Add greeting (Alpha): Added a causal encoder behind a flag." in (
        facts.as_text()
    )
    assert brief.short("x" * 400).endswith("...") and len(brief.short("x" * 400)) == 150
