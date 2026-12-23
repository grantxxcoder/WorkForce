"""The scorecard counts from the records: merges, spend and what needed the owner."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlmodel import Session

from workforce import scorecard
from workforce.api.app import create_app
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.chat.commands import OwnerCommands
from workforce.models import Agent, TaskStatus, Transcript
from workforce.workflows.execution import LADDER

S = TaskStatus
TO_SIGNOFF = (S.READY, S.IN_PROGRESS, S.IN_QA, S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF)


def merged(session: Session, team: int, who: int, title: str, *, before=()) -> int:
    """A task taken to done, with whatever happened ``before`` it reached sign-off."""
    board = Board(session)
    task = board.create_task(team_id=team, title=title, created_by="owner")
    board.assign(task.id, who, actor="owner")
    for step in before:
        step(board, task)
    for status in TO_SIGNOFF:
        if task.status is not status:
            board.transition(task.id, status, actor="test")
    board.transition(task.id, S.DONE, actor="owner")
    return task.id


def spent(session: Session, agent: int, cost: float, when: datetime | None = None) -> None:
    session.add(Transcript(agent_id=agent, agent_label="x", about="task:1", prompt="",
                           reply="", ok=True, cost_usd=cost,
                           created_at=when or datetime.now(UTC)))  # fmt: skip


def test_first_time_passes_cost_per_merge_and_what_needed_the_owner(engine, ids):
    def failed_once(board, task):
        board.transition(task.id, S.READY, actor="test")
        board.transition(task.id, S.IN_PROGRESS, actor="test")
        board.transition(
            task.id, S.READY, actor=LADDER, detail="Trying again with what went wrong: x"
        )
        task.attempts = 1

    def waited_for_an_answer(board, task):
        board.transition(task.id, S.READY, actor="test")
        board.transition(task.id, S.IN_PROGRESS, actor="test")
        board.transition(task.id, S.BLOCKED, actor="test", detail="Waiting for an answer: which?")
        board.transition(task.id, S.READY, actor="owner", detail="Question answered")

    with Session(engine) as session:
        merged(session, ids.alpha, ids.ada, "Clean")
        merged(session, ids.alpha, ids.ada, "Asked a question first", before=[waited_for_an_answer])
        merged(session, ids.alpha, ids.ada, "Failed once", before=[failed_once])
        merged(session, ids.beta, ids.cy, "Beta's")
        spent(session, ids.ada, 1.50)
        spent(session, ids.cy, 0.50)
        spent(session, ids.cap, 2.00)  # the Captain's planning counts too
        spent(session, ids.ada, 9.0, datetime.now(UTC) - timedelta(weeks=1))  # last week
        ChainOfCommand(session).ask(session.get_one(Agent, ids.cap), "Which repo?")
        session.commit()

        card = scorecard.scorecard(session, weeks=2)

    this, last = card["weeks"]
    assert this["so_far"] and not last["so_far"]
    assert (this["merged"], this["first_time"], this["pass_rate"]) == (4, 3, 0.75)
    assert (this["spend_usd"], this["cost_per_merge_usd"]) == (4.0, 1.0)
    # Four sign-offs and one question; waiting for an answer is not being stuck.
    assert this["needed_you_by_kind"] == {"questions": 1, "signoffs": 4, "blocked": 0}
    assert this["needed_you"] == 5
    assert this["ladder"]["retried"] == 1
    alpha = next(team for team in this["teams"] if team["team"] == "Alpha")
    assert (alpha["merged"], alpha["first_time"], alpha["spend_usd"]) == (3, 2, 1.5)
    assert (last["merged"], last["spend_usd"], last["cost_per_merge_usd"]) == (0, 9.0, None)


def test_sent_back_retried_or_stuck_is_not_a_first_time_pass(engine, ids):
    def sent_back_by_the_owner(board, task):
        for status in TO_SIGNOFF:
            board.transition(task.id, status, actor="test")
        board.log(task, "owner", "feedback", "Three, not two")
        board.transition(task.id, S.READY, actor="owner", detail="Changes requested")

    def stuck(board, task):
        board.transition(task.id, S.READY, actor="test")
        board.transition(task.id, S.IN_PROGRESS, actor="test")
        board.transition(task.id, S.BLOCKED, actor="test", detail="Agent made no changes")
        board.retry(task.id, actor="owner")

    with Session(engine) as session:
        merged(session, ids.alpha, ids.ada, "Sent back", before=[sent_back_by_the_owner])
        merged(session, ids.alpha, ids.ada, "Stuck", before=[stuck])
        session.commit()
        this = scorecard.scorecard(session, weeks=1)["weeks"][0]

    assert (this["merged"], this["first_time"]) == (2, 0)
    assert this["needed_you_by_kind"]["blocked"] == 1
    assert this["needed_you_by_kind"]["signoffs"] == 3  # sent back once, then twice to done
    assert this["median_wait_minutes"] == 0


def test_the_ladder_question_is_counted_as_settled_below_or_reaching_the_owner(engine, ids):
    with Session(engine) as session:
        chain = ChainOfCommand(session)
        ada = session.get_one(Agent, ids.ada)
        settled = chain.ask(ada, "I have tried this task 3 times and it keeps failing.")
        chain.answer(settled.id, "Edit one file only.", answered_by="Lena (Lead)")
        climbing = chain.ask(ada, "I have tried this task 3 times and it keeps failing.")
        chain.escalate(chain.escalate(climbing))
        session.commit()
        this = scorecard.scorecard(session, weeks=1)["weeks"][0]

    assert (this["ladder"]["settled_below_you"], this["ladder"]["reached_you"]) == (1, 1)
    assert this["needed_you_by_kind"]["questions"] == 1  # only the one that reached him


def test_weeks_run_monday_to_sunday_in_the_owners_time_zone(engine):
    sunday_night = datetime(2026, 12, 27, 23, 30, tzinfo=UTC)  # London is on UTC in winter
    with Session(engine) as session:
        weeks = scorecard.scorecard(session, weeks=3, now=sunday_night)["weeks"]
    assert [week["week_of"] for week in weeks] == ["2026-12-21", "2026-12-14", "2026-12-07"]


def test_the_chat_and_the_office_show_it_and_only_whose_it_is(engine, ids):
    with Session(engine) as session:
        merged(session, ids.alpha, ids.ada, "Clean")
        spent(session, ids.ada, 0.4)
        session.commit()
        text = OwnerCommands(session, github=None).handle("/scorecard")  # type: ignore[arg-type]
    assert "First-time pass: 1 of 1 (100%)" in text
    assert "Cost per merged change: $0.40" in text
    assert "- Alpha: 1 of 1 (100%), $0.40" in text

    api = TestClient(create_app(engine, password="open sesame"))
    card = api.get("/office/scorecard?weeks=4").json()
    assert len(card["weeks"]) == 4 and card["weeks"][0]["merged"] == 1
    assert "Scorecard" in api.get("/office").text
    assert api.get("/office/static/scorecard.js").status_code == 200


def test_nothing_happened_reads_plainly(engine):
    with Session(engine) as session:
        text = scorecard.report(scorecard.scorecard(session, weeks=2))
    assert "First-time pass: nothing merged" in text
    assert "no merges (spent $0.00)" in text
