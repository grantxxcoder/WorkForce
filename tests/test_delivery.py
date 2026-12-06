"""A finished brief becomes a presentation with speaker notes, emailed to the owner."""

import json
import tempfile
from datetime import time
from pathlib import Path

import pytest
from pptx import Presentation
from sqlmodel import Session, select

from tests.conftest import fresh_seed, git, writes
from tests.test_chat import FakeGitHub
from tests.test_packages import say
from workforce.delivery import deck as decks
from workforce.delivery.mail import MailError
from workforce.models import Delivery, Task
from workforce.models import TaskStatus as S
from workforce.notifications import Notifier
from workforce.owner import OwnerDesk
from workforce.seed import seed
from workforce.workflows.delivering import Delivering

ISO = """# Governing well
A briefing for the board
Notes:
Welcome everyone.
---
# ISO 37000 in one slide
- Purpose comes first
  - The board defines it
- Eleven principles
Speaker notes: Walk through the two points.
"""
KING = "# King V\n- Outcomes, not boxes\nNotes:\nExplain apply-and-explain.\n"


class Outbox:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.broken = ""

    def send(self, *, to: str, subject: str, body: str, attachments: list[Path]) -> None:
        if self.broken:
            raise MailError(self.broken)
        names = [path.name for path in attachments]
        self.sent.append({"to": to, "subject": subject, "body": body, "files": names})


@pytest.fixture
def studio(harness, tmp_path):
    """Demo delivers its deck folder by email once a brief is signed off."""
    data = fresh_seed()
    data["projects"][0]["deliver"] = {"slides": "src/deck/*.md", "email_to": "ceo@example.com"}
    with Session(harness.engine) as session:
        seed(session, data)
        session.commit()
    outbox = Outbox()
    harness.dispatcher._workflows.append(
        Delivering(harness.engine, harness.staff, mailer=outbox, out_dir=tmp_path / "out")
    )
    harness.outbox = outbox
    return harness


def brief_and_build(studio) -> list[int]:
    """The owner briefs the team; two experts write their slides and reviews pass."""
    plan = {
        "tasks": [
            {"title": "ISO slides", "description": "Write src/deck/01-iso.md", "assignee": "Ada"},
            {"title": "King slides", "description": "Write src/deck/02-king.md", "assignee": "Bo"},
        ]
    }
    studio.runner.script("Lena", json.dumps(plan), "APPROVE", "APPROVE")
    studio.runner.script("Ada", writes("src/deck/01-iso.md", "ISO slides written.", ISO))
    studio.runner.script("Bo", writes("src/deck/02-king.md", "King slides written.", KING))
    studio.runner.script("Quinn", "APPROVE: fine", "APPROVE: fine")
    say(studio, "/brief Alpha: A three-slide governance briefing")
    studio.drain()
    with Session(studio.engine) as session:
        tasks = session.exec(select(Task).order_by(Task.id)).all()
        assert [task.status for task in tasks] == [S.AWAITING_SIGNOFF] * 2, [
            task.blocked_reason for task in tasks
        ]
        return [task.id for task in tasks]


def sign_off(studio, task_id: int) -> None:
    with Session(studio.engine) as session:
        OwnerDesk(session).approve(task_id, FakeGitHub())
        session.commit()
    merge(studio, studio.task(task_id).branch)


def merge(studio, branch: str) -> None:
    """What GitHub does when the owner signs off: the branch lands on main."""
    with tempfile.TemporaryDirectory() as scratch:
        git(Path(scratch), "clone", "-q", str(studio.remote), "repo")
        clone = Path(scratch) / "repo"
        git(clone, "-c", "user.name=o", "-c", "user.email=o@x", "merge", "-q", f"origin/{branch}")
        git(clone, "push", "-q", "origin", "HEAD:main")


def announcements(studio) -> list[str]:
    with Session(studio.engine) as session:
        notifier = Notifier(
            session, notify_from=time(12), notify_until=time(12), timezone="Europe/London"
        )
        notifier.collect()
        session.commit()
        return [n.text for n in notifier.due() if "PRESENTATION" in n.text or "DELIVERED" in n.text]


def test_nothing_is_sent_until_every_task_of_the_brief_is_signed_off(studio):
    first, second = brief_and_build(studio)
    sign_off(studio, first)
    studio.drain()
    assert studio.outbox.sent == []

    sign_off(studio, second)
    studio.drain()
    (mail,) = studio.outbox.sent
    assert mail["to"] == "ceo@example.com"
    assert mail["subject"] == "Your presentation: Governing well"
    assert mail["files"] == ["Governing-well-1.pptx", "Governing-well-1-speaker-notes.txt"]
    assert "3 slides" in mail["body"] and "Cost: $" in mail["body"]
    studio.drain()
    assert len(studio.outbox.sent) == 1, "a brief is delivered once"

    (told,) = announcements(studio)
    assert told.startswith('DELIVERED: "Governing well", 3 slides with speaker notes.')
    assert "Check your email: it was sent to ceo@example.com." in told
    assert "It took 7 agent runs and cost $" in told


def test_the_file_holds_every_slide_in_order_with_its_notes(studio, tmp_path):
    for task in brief_and_build(studio):
        sign_off(studio, task)
    studio.drain()
    slides = list(Presentation(str(tmp_path / "out" / "Governing-well-1.pptx")).slides)
    texts = [
        [shape.text_frame.text for shape in slide.shapes if shape.text_frame.text]
        for slide in slides
    ]
    assert [text[0] for text in texts] == ["Governing well", "ISO 37000 in one slide", "King V"]
    assert "A briefing for the board" in texts[0]
    assert "•  Purpose comes first\n-  The board defines it\n•  Eleven principles" in texts[1]
    notes = [slide.notes_slide.notes_text_frame.text for slide in slides]
    assert notes == ["Welcome everyone.", "Walk through the two points.",
                     "Explain apply-and-explain."]  # fmt: skip
    spoken = (tmp_path / "out" / "Governing-well-1-speaker-notes.txt").read_text()
    assert "Slide 3: King V\nExplain apply-and-explain." in spoken


def test_a_failed_email_keeps_the_file_says_so_and_can_be_sent_again(studio):
    studio.outbox.broken = "SMTPAuthenticationError: bad password"
    for task in brief_and_build(studio):
        sign_off(studio, task)
    studio.drain()
    (told,) = announcements(studio)
    assert told.startswith('PRESENTATION BUILT, NOT EMAILED: "Governing well", 3 slides.')
    assert "the email failed. SMTPAuthenticationError: bad password" in told
    assert "/deliver 1 to try again" in told

    studio.outbox.broken = ""
    assert say(studio, "/deliver 1") == ("Building and sending the presentation for brief 1 again.")
    studio.drain()
    assert len(studio.outbox.sent) == 1
    assert any(text.startswith("DELIVERED") for text in announcements(studio))
    assert say(studio, "/deliver 9").startswith("Not done: Brief 9 has not been delivered.")


def test_without_a_mail_account_the_presentation_is_saved_and_the_owner_told(studio):
    studio.dispatcher._workflows[-1]._mailer = None
    for task in brief_and_build(studio):
        sign_off(studio, task)
    studio.drain()
    with Session(studio.engine) as session:
        record = session.exec(select(Delivery)).one()
    assert not record.sent and Path(record.file).is_file()
    assert record.detail == "Saved only: no mail account is set up."


def test_a_project_that_delivers_nothing_is_left_alone(harness, tmp_path):
    outbox = Outbox()
    harness.dispatcher._workflows.append(
        Delivering(harness.engine, harness.staff, mailer=outbox, out_dir=tmp_path / "out")
    )
    harness.outbox = outbox
    for task in brief_and_build(harness):
        sign_off(harness, task)
    harness.drain()
    assert outbox.sent == []
    with Session(harness.engine) as session:
        assert session.exec(select(Delivery)).all() == []


def test_slides_that_cannot_be_read_say_where_the_problem_is():
    with pytest.raises(decks.DeckError, match=r"a\.md, slide 2 has no title"):
        decks.parse([("a.md", "# One\n- x\n---\n- no title here\n")])
    with pytest.raises(decks.DeckError, match=r"b\.md, slide 1 has two titles"):
        decks.parse([("b.md", "# One\n- x\n# Two\n- y\n")])
    with pytest.raises(decks.DeckError, match="There are no slides"):
        decks.parse([("c.md", "\n---\n")])
    deck = decks.parse([("d.md", "# Only\n- point\n")])
    assert deck.without_notes == 1 and "(no notes)" in decks.notes_document(deck)
