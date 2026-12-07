"""End-to-end flows through the whole hierarchy, with scripted agents and real git."""

import json

import pytest
from sqlmodel import Session, select

from tests.conftest import Harness, git, writes
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.board.service import Board, BoardError
from workforce.chain import ChainOfCommand
from workforce.models import (
    Agent,
    Brief,
    Directive,
    PlanStatus,
    Question,
    QuestionStatus,
    Task,
    Transcript,
)
from workforce.models import TaskStatus as S
from workforce.owner import OwnerDesk


def plan(*tasks: tuple[str, str]) -> str:
    return json.dumps(
        {"tasks": [{"title": t, "description": f"Do: {t}", "assignee": who} for t, who in tasks]}
    )


def owner(harness: Harness, action):
    with Session(harness.engine) as session:
        result = action(OwnerDesk(session))
        session.commit()
        return result


def only_task(harness: Harness) -> Task:
    with Session(harness.engine) as session:
        return session.exec(select(Task)).one()


def questions(harness: Harness) -> list[Question]:
    with Session(harness.engine) as session:
        return list(session.exec(select(Question).order_by(Question.id)))


def add_ready_task(harness: Harness, team: int, agent: int, title: str = "Solo job") -> int:
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=team, title=title, created_by="owner")
        board.assign(task.id, agent, actor="owner")
        board.transition(task.id, S.READY, actor="owner")
        session.commit()
        return task.id


def test_directive_flows_down_and_work_flows_back_up_through_review(harness):
    def rework(request: AgentRequest) -> AgentOutcome:
        assert "- add a docstring" in request.prompt
        target = request.worktree / "src" / "greeting.py"
        assert target.read_text() == "hello\n", "rework must resume the earlier attempt"
        target.write_text('"""Greets."""\nhello\n')
        return AgentOutcome(ok=True, summary="Added the docstring.", cost_usd=0.1)

    runner = harness.runner
    runner.script("Cap", '{"assignments": [{"team": "Alpha", "brief": "Add a greeting module"}]}')
    runner.script(
        "Lena",
        "```json\n" + plan(("Add greeting", "Ada")) + "\n```\nTEAM NOTE: greetings live in src/",
        "APPROVE: ready for the owner",
    )
    runner.script("Ada", writes("src/greeting.py"), rework)
    runner.script("Quinn", "CHANGES: add a docstring", "APPROVE: does what the task asks")

    owner(harness, lambda desk: desk.direct("We need a greeting"))
    harness.drain()

    assert runner.order == ["Cap", "Lena", "Ada", "Quinn", "Ada", "Quinn", "Lena"]
    task = only_task(harness)
    assert (task.status, task.review_rounds, task.created_by) == (
        S.AWAITING_SIGNOFF,
        1,
        "Lena (Lead)",
    )
    assert task.cost_usd == 0.25 + 0.1
    assert git(harness.remote, "show", f"{task.branch}:src/greeting.py").startswith('"""Greets."""')
    assert len(harness.pulls) == 2  # opened once, then re-requested for the rework

    with Session(harness.engine) as session:
        assert session.exec(select(Directive)).one().status is PlanStatus.PLANNED
        brief = session.exec(select(Brief)).one()
        assert (brief.status, brief.created_by, task.brief_id) == (
            PlanStatus.PLANNED,
            "Cap (Captain)",
            brief.id,
        )
        inbox = OwnerDesk(session).inbox()
        assert [t.id for t in inbox.awaiting_signoff] == [task.id]
        assert inbox.questions == [] and inbox.blocked == []

    # Governance: who could do what.
    captain, lead_plan, *_ = runner.requests_for("Cap") + runner.requests_for("Lena")
    assert captain.allowed_tools == [] and "Alpha: a code team" in captain.prompt
    assert lead_plan.write_scope == [] and "Engineer 1" in lead_plan.prompt
    assert "QA" in lead_plan.prompt and "do not give them build tasks" in lead_plan.prompt
    qa_first = runner.requests_for("Quinn")[0]
    assert qa_first.write_scope == [] and "+hello" in qa_first.prompt
    # Memory: the Lead's team note reaches teammates on their later runs.
    assert "greetings live in src/" in runner.requests_for("Ada")[0].system_prompt
    # Personalities: only for those the owner talks to.
    assert "Decisive." in captain.system_prompt

    owner(harness, lambda desk: desk.request_changes(task.id, "rename the module"))
    assert harness.task(task.id).status is S.READY


def test_a_question_climbs_to_the_owner_and_the_answer_comes_back_down(harness, ids):
    def with_answer(request: AgentRequest) -> AgentOutcome:
        assert "Q: Which language?" in request.prompt
        assert "A: French [from owner]" in request.prompt
        return writes("src/farewell.py")(request)

    runner = harness.runner
    runner.script(
        "Lena",
        plan(("Add farewell", "Ada")),
        "ESCALATE",
        "APPROVE",
    )
    runner.script("Ada", "QUESTION: Which language?", with_answer)
    runner.script("Cap", "ESCALATE: The brief does not name a language.")
    runner.script("Quinn", "APPROVE")

    owner(harness, lambda desk: desk.brief_team(ids.alpha, "Add a farewell"))
    harness.drain()

    task = only_task(harness)
    assert task.status is S.BLOCKED
    chain = questions(harness)
    assert [(q.asker_id, q.recipient_id) for q in chain] == [
        (ids.ada, ids.lena),
        (ids.lena, ids.cap),
        (ids.cap, None),
    ]
    assert chain[1].text == "Which language?"  # passed up word for word
    assert [q.status for q in chain] == [
        QuestionStatus.ESCALATED,
        QuestionStatus.ESCALATED,
        QuestionStatus.OPEN,
    ]
    lead_answering = runner.requests_for("Lena")[1]
    assert (
        "Engineer 1 reports to you" in lead_answering.prompt
        and "Add a farewell" in lead_answering.prompt
    )
    with Session(harness.engine) as session:
        inbox = OwnerDesk(session).inbox()
        # The owner sees the worker's own words, plus a note clearly marked as the Captain's.
        assert [q.text for q in inbox.questions] == [
            "Which language?\n\n[Note added by Cap (Captain): The brief does not name a language.]"
        ]
        assert ChainOfCommand(session).about(inbox.questions[0]) == "task #1: Add farewell"
        assert inbox.blocked == []  # it is waiting on an answer, not stuck

    owner(harness, lambda desk: desk.answer(chain[2].id, "French"))
    assert {q.status for q in questions(harness)} == {QuestionStatus.ANSWERED}
    harness.drain()

    assert harness.task(task.id).status is S.AWAITING_SIGNOFF
    assert runner.order == ["Lena", "Ada", "Lena", "Cap", "Ada", "Quinn", "Lena"]


def test_a_lead_who_knows_answers_without_bothering_anyone_above(harness, ids):
    runner = harness.runner
    runner.script("Lena", "ANSWER: Use English.", "APPROVE")
    runner.script("Ada", "QUESTION: Which language?", writes("src/x.py"))
    runner.script("Quinn", "APPROVE")
    task_id = add_ready_task(harness, ids.alpha, ids.ada)

    harness.drain()

    assert harness.task(task_id).status is S.AWAITING_SIGNOFF
    assert "Cap" not in runner.order
    assert "A: Use English. [from Lena (Lead)]" in runner.requests_for("Ada")[1].prompt


def test_an_unusable_reply_to_a_question_sends_it_up_rather_than_guessing(harness, ids):
    harness.runner.script("Ada", "QUESTION: Which language?")
    harness.runner.script("Lena", "Probably English, I guess?")
    harness.runner.script("Cap", "ANSWER: English.")
    task_id = add_ready_task(harness, ids.alpha, ids.ada)
    harness.runner.script("Ada", "QUESTION: And which dialect?")  # stops the flow again

    harness.drain()

    first, second, *_ = questions(harness)
    assert (second.asker_id, second.recipient_id, second.text) == (ids.lena, ids.cap, first.text)
    assert (first.answer, first.answered_by) == ("English.", "Cap (Captain)")
    assert harness.task(task_id).status is S.BLOCKED


def test_work_sent_back_too_often_stops_and_asks_the_lead(make_harness, ids):
    harness = make_harness(max_review_rounds=2)
    harness.runner.script("Ada", writes("src/a.py"), writes("src/a.py", content="again\n"))
    harness.runner.script("Quinn", "CHANGES: wrong", "CHANGES: still wrong")
    harness.runner.script("Lena", "ESCALATE: Task keeps failing review; how to proceed?")
    harness.runner.script("Cap", "ESCALATE: A task keeps failing review. Rescope or drop it?")
    task_id = add_ready_task(harness, ids.alpha, ids.ada)

    harness.drain()

    task = harness.task(task_id)
    assert (task.status, task.review_rounds) == (S.BLOCKED, 2)
    first = questions(harness)[0]
    assert (first.asker_id, first.recipient_id) == (ids.ada, ids.lena)
    assert "still wrong" in first.text


def test_a_team_without_lead_or_qa_goes_straight_to_the_owner(harness, ids):
    harness.runner.script("Cy", writes("src/solo.py"))
    task_id = add_ready_task(harness, ids.beta, ids.cy)

    harness.drain()

    assert harness.task(task_id).status is S.AWAITING_SIGNOFF
    assert harness.runner.order == ["Cy"]
    with Session(harness.engine) as session:
        details = [event.detail for event in Board(session).events(task_id)]
        assert any("QA skipped" in detail for detail in details)
        assert any("no Lead" in detail for detail in details)
        chain = ChainOfCommand(session)
        assert chain.superior_of(session.get_one(Agent, ids.cy)).id == ids.cap
        assert chain.superior_of(session.get_one(Agent, ids.lena)).id == ids.cap
        assert chain.superior_of(session.get_one(Agent, ids.cap)) is None


def test_the_author_never_reviews_their_own_work(harness, ids):
    """Quinn is the only reviewer on Alpha; work authored by Quinn skips QA."""
    harness.runner.script("Quinn", "Reviewed nothing.")
    harness.runner.script("Lena", "APPROVE")
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="x", created_by="owner")
        board.assign(task.id, ids.quinn, actor="owner")
        task.branch, task.status = "main", S.IN_QA
        session.add(task)
        session.commit()
        task_id = task.id

    harness.drain()

    assert harness.task(task_id).status is S.AWAITING_SIGNOFF
    assert harness.runner.order == ["Lena"]


def test_plans_that_cannot_be_used_fail_visibly_instead_of_looping(harness, ids):
    harness.runner.script("Cap", "I would rather chat about it.")
    harness.runner.script("Lena", plan(("Do it", "Nobody")), plan(("Do it", "Nobody")))
    owner(harness, lambda desk: desk.direct("Something vague"))
    owner(harness, lambda desk: desk.brief_team(ids.alpha, "Something"))
    owner(harness, lambda desk: desk.brief_team(ids.beta, "Beta has no Lead"))

    harness.drain()

    # The Lead gets one chance to put a refused plan right, and is told why it was refused.
    assert harness.runner.order == ["Lena", "Lena", "Cap"]
    assert "Your last plan could not be used" in harness.runner.requests_for("Lena")[1].prompt
    with Session(harness.engine) as session:
        inbox = OwnerDesk(session).inbox()
        assert "Expected a structured reply" in inbox.failed_directives[0].detail
        assert ["Nobody" in b.detail or "no Lead" in b.detail for b in inbox.failed_briefs] == [
            True,
            True,
        ]
        assert session.exec(select(Task)).all() == []


def test_planners_can_ask_before_planning(harness, ids):
    runner = harness.runner
    runner.script("Cap", '{"question": "Which project is this for?"}')
    owner(harness, lambda desk: desk.direct("Make it faster"))
    harness.drain()

    question = questions(harness)[0]
    assert (question.asker_id, question.recipient_id, question.directive_id) == (ids.cap, None, 1)
    runner.script("Cap", '{"assignments": [{"team": "Alpha", "brief": "Speed up Demo"}]}')
    runner.script("Lena", '{"question": "Faster at start-up or at runtime?"}')
    runner.script("Cap", "ANSWER: At start-up.")
    runner.script("Lena", plan(("Speed up start-up", "Ada")))
    runner.script("Ada", "QUESTION: stop here")
    owner(harness, lambda desk: desk.answer(question.id, "The Demo project"))
    harness.drain()

    assert "A: The Demo project [from owner]" in runner.requests_for("Cap")[1].prompt
    assert "A: At start-up. [from Cap (Captain)]" in runner.requests_for("Lena")[1].prompt
    assert only_task(harness).title == "Speed up start-up"


def test_a_reviewer_who_gives_no_verdict_blocks_the_task(harness, ids):
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "Hmm, interesting.")
    task_id = add_ready_task(harness, ids.alpha, ids.ada)

    harness.drain()

    task = harness.task(task_id)
    assert task.status is S.BLOCKED and "Expected a structured reply" in task.blocked_reason
    with Session(harness.engine) as session:
        assert [t.id for t in OwnerDesk(session).inbox().blocked] == [task_id]

    harness.runner.script("Quinn", "APPROVE: Looks right.")
    harness.runner.script("Lena", "APPROVE")
    with Session(harness.engine) as session:
        assert Board(session).retry(task_id, actor="owner").status is S.IN_QA  # not redone
        session.commit()
    harness.drain()
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF
    assert harness.runner.order == ["Ada", "Quinn", "Quinn", "Lena"]


def test_reviewers_cannot_be_given_tasks(harness, ids):
    """Seen live: a Lead planned a 'review the PR' task, which then ran beside the real work."""
    harness.runner.script("Lena", plan(("Add greeting", "Ada"), ("Review the PR", "Quinn")))
    owner(harness, lambda desk: desk.brief_team(ids.alpha, "Add a greeting"))

    harness.drain()

    with Session(harness.engine) as session:
        failed = OwnerDesk(session).inbox().failed_briefs
        assert "QA, who only reviews" in failed[0].detail
        assert session.exec(select(Task)).all() == []  # nothing from a refused plan is kept
    plan_prompt = harness.runner.requests_for("Lena")[0]
    assert "reviewers take no tasks" in plan_prompt.prompt
    assert "Nobody creates or assigns review tasks" in plan_prompt.system_prompt


def test_a_lead_sees_workers_by_role_and_assigns_them_that_way(harness, ids):
    harness.runner.script("Lena", plan(("Add greeting", "Engineer 2")))
    owner(harness, lambda desk: desk.brief_team(ids.alpha, "Add a greeting"))
    harness.dispatcher.tick()
    harness.dispatcher.wait_idle()

    roster = harness.runner.requests_for("Lena")[0].prompt
    assert "- Engineer 1:" in roster and "- Engineer 2:" in roster and "- QA:" in roster
    assert "Ada" not in roster and "Bo" not in roster
    with Session(harness.engine) as session:
        assert session.exec(select(Task)).one().assignee_id == ids.bo


def test_every_run_is_recorded_word_for_word(harness, ids):
    harness.runner.script("Ada", writes("src/a.py", "Added it.\nNOTE: keep it small"))
    harness.runner.script("Quinn", "APPROVE: fine")
    harness.runner.script("Lena", "APPROVE")
    task_id = add_ready_task(harness, ids.alpha, ids.ada)

    harness.drain()

    with Session(harness.engine) as session:
        entries = list(session.exec(select(Transcript).order_by(Transcript.id)))
    assert [(e.agent_label, e.about) for e in entries] == [
        ("Engineer 1", f"task:{task_id}"),
        ("QA", f"qa:{task_id}"),
        ("Lena (Lead)", f"approval:{task_id}"),
    ]
    assert json.loads(entries[0].reply) == {
        "notes": ["keep it small"],
        "team_notes": [],
        "status": "done",
        "summary": "Added it.",
        "question": "",
    }
    assert entries[0].prompt.startswith(f"Task #{task_id}: Solo job")
    assert (entries[0].ok, entries[0].cost_usd, entries[0].turns) == (True, 0.25, 3)


def test_cancelling_a_task_closes_its_questions_at_every_level(harness, ids):
    harness.runner.script("Ada", "QUESTION: Which language?")
    harness.runner.script("Lena", "ESCALATE")
    harness.runner.script("Cap", "ESCALATE")
    task_id = add_ready_task(harness, ids.alpha, ids.ada)
    harness.drain()
    assert len(questions(harness)) == 3

    owner(harness, lambda desk: desk.cancel(task_id, "Not needed"))
    harness.drain()  # nothing is left for anyone to do

    assert harness.task(task_id).status is S.CANCELLED
    assert {q.status for q in questions(harness)} == {QuestionStatus.ANSWERED}
    assert harness.runner.order == ["Ada", "Lena", "Cap"]
    with Session(harness.engine) as session:
        assert OwnerDesk(session).inbox().is_empty


def test_a_failed_request_can_be_replanned_keeping_the_answers_already_given(harness, ids):
    """Seen live: planning failed after the owner had answered the Captain's question."""
    runner = harness.runner
    runner.script("Cap", '{"question": "What should the theme feel like?"}')
    owner(harness, lambda desk: desk.direct("Add a new theme"))
    harness.drain()
    owner(harness, lambda desk: desk.answer(1, "Like a bootcamp. Call it Warrior."))
    runner.script("Cap", "The system blocked my tool.")
    harness.drain()
    with Session(harness.engine) as session:
        assert len(OwnerDesk(session).inbox().failed_directives) == 1

    runner.script("Cap", '{"assignments": [{"team": "Alpha", "brief": "Add the Warrior theme"}]}')
    runner.script("Lena", plan(("Add Warrior theme", "Ada")))
    runner.script("Ada", "QUESTION: stop here")
    owner(harness, lambda desk: desk.replan(1))
    harness.drain()

    assert (
        "A: Like a bootcamp. Call it Warrior. [from owner]" in runner.requests_for("Cap")[2].prompt
    )
    assert only_task(harness).title == "Add Warrior theme"
    with Session(harness.engine) as session:
        assert OwnerDesk(session).inbox().failed_directives == []
        with pytest.raises(BoardError, match="only failed ones"):
            OwnerDesk(session).replan(1)
        with pytest.raises(BoardError, match="does not exist"):
            OwnerDesk(session).replan(9, brief=True)


def test_a_rework_that_only_corrects_the_report_goes_back_to_review(harness, ids):
    """Seen live: QA wanted the summary fixed; the worker changed no files and was blocked."""
    runner = harness.runner
    runner.script(
        "Ada", writes("src/tour.py", "Adds a tour with 3 steps."), "Adds a tour with 10 steps."
    )
    runner.script("Quinn", "CHANGES: the summary says 3 steps but the code has 10", "APPROVE")
    runner.script("Lena", "APPROVE")
    task_id = add_ready_task(harness, ids.alpha, ids.ada, "Add tour")

    harness.drain()

    task = harness.task(task_id)
    assert (task.status, task.review_rounds) == (S.AWAITING_SIGNOFF, 1)
    assert task.summary == "Adds a tour with 10 steps."
    assert harness.pulls[-1] == {
        "body": f"Task #{task_id}, by Engineer 1.\n\nAdds a tour with 10 steps."
    }
    assert "Adds a tour with 10 steps." in runner.requests_for("Quinn")[1].prompt
    assert git(harness.remote, "show", f"{task.branch}:src/tour.py") == "hello\n"  # untouched
    with Session(harness.engine) as session:
        details = [event.detail for event in Board(session).events(task_id)]
    assert any("Report corrected; no file changes were needed" in detail for detail in details)
