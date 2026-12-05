"""Error reports jump the queue; QA tells the owner what to check for himself."""

import json

import pytest
from sqlmodel import Session, select

from tests.conftest import Harness, writes
from tests.test_telegram import notifier_for
from workforce.agents.protocol import MAX_CHECKS, Verdict
from workforce.board.service import Board, BoardError
from workforce.dispatcher import Dispatcher
from workforce.github.client import GitHubClient
from workforce.models import Brief, Directive, Task
from workforce.models import TaskStatus as S
from workforce.owner import OwnerDesk
from workforce.reports import NOTHING_TO_CHECK, signoff_reports, task_report
from workforce.telegram.commands import OwnerCommands
from workforce.workflows.base import Job

ERROR = "TypeError: tour is undefined at home.js:42"


def to_alpha(brief: str) -> str:
    return json.dumps({"assignments": [{"team": "Alpha", "brief": brief}]})


def one_task(title: str) -> str:
    return json.dumps({"tasks": [{"title": title, "description": title, "assignee": "Ada"}]})


def desk(harness: Harness, action):
    with Session(harness.engine) as session:
        result = action(OwnerDesk(session))
        session.commit()
        return result


def test_an_error_report_is_fixed_before_work_that_was_waiting(harness):
    runner = harness.runner
    runner.script("Cap", to_alpha("Fix the tour crash"), to_alpha("Add a footer"))
    runner.script("Lena", one_task("Fix tour"), "APPROVE", one_task("Add footer"), "APPROVE")
    runner.script("Ada", writes("src/fix.py"), writes("src/footer.py"))
    runner.script("Quinn", "APPROVE: fixed", "APPROVE: added")

    desk(harness, lambda d: d.direct("We need a footer"))  # asked for first
    desk(harness, lambda d: d.report_error(ERROR))
    harness.drain()

    first_plan = runner.requests_for("Cap")[0].prompt
    assert "ERROR REPORT from the owner" in first_plan and ERROR in first_plan
    # The whole fix, from plan to approval, happens before the footer is even planned.
    assert runner.order == ["Cap", "Lena", "Ada", "Quinn", "Lena"] * 2
    with Session(harness.engine) as session:
        rows = [*session.exec(select(Directive)), *session.exec(select(Brief))]
        assert sorted((type(row).__name__, row.text[:5], row.urgent) for row in rows) == [
            ("Brief", "Add a", False),
            ("Brief", "Fix t", True),
            ("Directive", "ERROR", True),
            ("Directive", "We ne", False),
        ]
        tasks = session.exec(select(Task).order_by(Task.id)).all()
        assert [(task.title, task.urgent) for task in tasks] == [
            ("Fix tour", True),
            ("Add footer", False),
        ]


def test_an_empty_error_report_is_refused(harness):
    with pytest.raises(BoardError, match="no error message"):
        desk(harness, lambda d: d.report_error("  "))


class Queue:
    """A workflow whose waiting jobs the test sets directly."""

    def __init__(self) -> None:
        self.waiting: list[tuple[str, bool]] = []
        self.started: list[str] = []

    def pending(self, _session: Session) -> list[Job]:
        return [
            Job(key, None, lambda key=key: self._run(key), urgent)
            for key, urgent in self.waiting
            if key not in self.started
        ]

    def _run(self, key: str) -> None:
        self.started.append(key)


def test_urgent_work_goes_ahead_of_waiting_work_but_never_interrupts(engine):
    queue = Queue()
    dispatcher = Dispatcher(engine, [queue], max_running=1, poll_interval=0.01)
    queue.waiting = [("current", False), ("new", False)]
    dispatcher.tick()  # "current" has started
    queue.waiting.append(("error", True))
    for _ in range(3):
        dispatcher.wait_idle()
        dispatcher.tick()
    dispatcher.wait_idle()
    assert queue.started == ["current", "error", "new"]


def test_qa_tells_the_owner_what_to_check_himself(harness):
    runner = harness.runner
    runner.script("Cap", to_alpha("Add a tour"))
    runner.script("Lena", one_task("Add tour"), "APPROVE: ready")
    runner.script("Ada", writes("src/tour.py", summary="Added the tour button."))
    runner.script(
        "Quinn",
        "APPROVE: works\nCHECK: Open the home page and click Take a tour\nCHECK: Press Esc; "
        "the tour closes",
    )
    desk(harness, lambda d: d.direct("We need a tour"))
    harness.drain()

    assert (
        f"at most {MAX_CHECKS} steps the owner should do" in runner.requests_for("Quinn")[0].prompt
    )
    assert "Leave checks empty" in runner.requests_for("Lena")[1].prompt
    with Session(harness.engine) as session:
        task = session.exec(select(Task)).one()
        assert task.status is S.AWAITING_SIGNOFF
        assert task_report(session, task) == (
            "Task 1: Add tour [awaiting_signoff]\n"
            "Changed: Added the tour button.\n"
            f"Pull request: {task.pr_url}\n"
            "To check yourself:\n"
            "  1. Open the home page and click Take a tour\n"
            "  2. Press Esc; the tour closes"
        )
        assert signoff_reports(session) == [task_report(session, task)]
        notifier = notifier_for(session)
        notifier.collect()
        (announcement,) = [n.text for n in session.exec(select(notifier_model()))]
        assert "  2. Press Esc; the tour closes\n\n/approve 1" in announcement
    # The pull request description carries the same list, as boxes to tick.
    assert harness.pulls[-1]["body"] == (
        "Task #1, by Ada (Engineer).\n\nAdded the tour button.\n\n## To check yourself\n"
        "- [ ] Open the home page and click Take a tour\n- [ ] Press Esc; the tour closes"
    )


def notifier_model():
    from workforce.models import Notification

    return Notification


def test_a_task_qa_gave_no_checklist_for_says_so(engine, ids):
    with Session(engine) as session:
        task = Board(session).create_task(team_id=ids.alpha, title="Tidy", created_by="owner")
        assert task_report(session, task).endswith(NOTHING_TO_CHECK)
        assert signoff_reports(session) == []


def test_a_checklist_is_kept_short():
    steps = [f"step {number}" for number in range(MAX_CHECKS + 2)] + [" "]
    approve = {"notes": [], "team_notes": [], "decision": "approve", "report": "ok"}
    assert Verdict(**approve, checks=steps).checks == steps[:MAX_CHECKS]
    assert Verdict(**approve, checks=[" a ", " "]).checks == ["a"]
    assert Verdict(**approve).checks == []


def test_errors_and_reports_from_telegram(engine, ids):
    def say(text: str) -> str:
        with Session(engine) as session:
            reply = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle(text)
            session.commit()
            return reply

    assert say(f"/error {ERROR}") == "Error report 1 sent to the Captain, marked urgent."
    assert say("/error") == "Not done: There is no error message to report"
    assert say("/report") == "Nothing is waiting for sign-off."
    with Session(engine) as session:
        directive = session.exec(select(Directive)).one()
        assert directive.urgent and directive.text.endswith(ERROR)
        task = Board(session).create_task(team_id=ids.alpha, title="Tidy", created_by="owner")
        session.commit()
        task_id = task.id
    assert say(f"/report {task_id}").startswith("Task 1: Tidy [backlog]")
