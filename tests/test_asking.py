"""How a question travels: who a stuck agent asks, in order, and how you are reached."""

import datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import writes
from workforce import asking
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import Board, BoardError
from workforce.chain import ChainOfCommand
from workforce.models import Agent, Notification, Question, TaskStatus
from workforce.notifications import Notifier

KEY = {PASSWORD_HEADER: "open sesame"}
LEAD, CAP, YOU = (asking._core(kind) for kind in (asking.LEAD, asking.CAPTAIN, asking.YOU))


def set_path(engine, ids, *rows):
    with Session(engine) as session:
        asking.set_team_path(session, ids.alpha, list(rows))
        session.commit()


def ask(engine, agent_id, text):
    with Session(engine) as session:
        asker = session.get_one(Agent, agent_id)
        question = ChainOfCommand(session).ask(asker, text)
        session.commit()
        return question.id


def recipient(engine, question_id):
    with Session(engine) as session:
        return session.get_one(Question, question_id).recipient_id


def test_a_questions_kind_is_read_from_its_words():
    assert asking.kinds_of("Which function should call this?") == {"code"}
    assert asking.kinds_of("Can we spend $20 a month on it?") == {"money"}
    assert asking.kinds_of("May I delete the old table?") == {"deleting"}
    assert asking.kinds_of("Where is the API key kept?") == {"access"}
    assert asking.kinds_of("Which design: a queue or a cron job?") == {"design"}
    assert asking.kinds_of("Should I drop the billing table?") == {"money", "deleting"}
    assert asking.may_answer({"answers": ["money", "deleting"]}, {"money", "deleting"})
    assert not asking.may_answer({"answers": ["money"]}, {"money", "deleting"})


def test_a_question_skips_whoever_may_not_answer_its_kind(engine, ids):
    set_path(engine, ids, {**LEAD, "answers": ["code", "design"]}, CAP, YOU)
    assert recipient(engine, ask(engine, ids.ada, "Which file holds the greeting?")) == ids.lena
    assert recipient(engine, ask(engine, ids.ada, "Can we pay for a bigger plan?")) == ids.cap

    set_path(engine, ids, {**LEAD, "on": False}, {**CAP, "answers": ["code"]}, YOU)
    assert recipient(engine, ask(engine, ids.ada, "Which file?")) == ids.cap
    assert recipient(engine, ask(engine, ids.ada, "May I delete it?")) is None, "straight to you"


def test_someone_with_a_role_can_be_asked_and_passes_it_on_down_the_list(engine, ids):
    qa = {"kind": "role", "role": "QA", "answers": ["design"]}
    set_path(engine, ids, qa, LEAD, CAP, YOU)
    first = ask(engine, ids.ada, "Which design is better here?")
    assert recipient(engine, first) == ids.quinn
    with Session(engine) as session:
        chain = ChainOfCommand(session)
        up = chain.escalate(session.get_one(Question, first), "Not mine to say")
        assert up.recipient_id == ids.lena and "Not mine to say" in up.text
        top = chain.escalate(chain.escalate(up))
        assert top.recipient_id is None, "and finally you"
        session.commit()
    # A code question is not QA's to answer here, so it starts with the Lead.
    assert recipient(engine, ask(engine, ids.ada, "Which file?")) == ids.lena


def test_a_question_climbs_the_list_through_the_whole_system(harness, ids):
    set_path(harness.engine, ids, {**LEAD, "answers": ["code"]}, CAP, YOU)
    harness.runner.script("Ada", "QUESTION: Which API key should the tests use?", writes("a.py"))
    harness.runner.script("Cap", "ANSWER: The test key in the vault")
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="Tests", created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, TaskStatus.READY, actor="owner")
        session.commit()
    harness.drain()
    assert harness.runner.order[:3] == ["Ada", "Cap", "Ada"], "the Lead is never asked"
    assert "The test key in the vault" in harness.runner.requests_for("Ada")[1].prompt


def notifier(session):
    return Notifier(session, notify_from=datetime.time(0), notify_until=datetime.time(23, 59),
                    timezone="UTC")  # fmt: skip


def test_the_list_says_how_you_are_reached(engine, ids):
    set_path(engine, ids, {**LEAD, "on": False}, {**CAP, "on": False}, {**YOU, "reach": "urgent"})
    loud = ask(engine, ids.ada, "Which file?")
    with Session(engine) as session:
        notifier(session).collect()
        session.commit()
        [note] = session.exec(select(Notification).where(Notification.question_id == loud)).all()
        assert note.urgent

    set_path(engine, ids, {**LEAD, "on": False}, {**CAP, "on": False}, {**YOU, "reach": "inbox"})
    quiet = ask(engine, ids.ada, "Which other file?")
    with Session(engine) as session:
        notifier(session).collect()
        session.commit()
        assert not session.exec(select(Notification).where(Notification.question_id == quiet)).all()
        assert quiet in [q.id for q in ChainOfCommand(session).open_for_owner()]


def test_a_list_is_checked(engine):
    role = {"kind": "role", "role": "QA", "answers": ["code"]}
    with Session(engine) as session:
        for rows, said in [
            ([LEAD, CAP], "always the last"),
            ([YOU, LEAD], "always the last"),
            ([LEAD, LEAD, YOU], "once"),
            ([*[role] * (asking.MAX_EXTRA + 1), YOU], "At most"),
            ([{**role, "role": "Nobody"}, YOU], "no role called"),
            ([{**role, "answers": []}, YOU], "Say which"),
            ([{**role, "answers": ["gossip"]}, YOU], "A question is one of"),
            ([{**YOU, "reach": "pigeon"}], "reached one of"),
        ]:
            with pytest.raises(BoardError, match=said):
                asking.clean_path(session, rows)
        tidy = asking.clean_path(session, [{**role, "answers": ["code", "anything"]}, YOU])
        assert tidy[0]["answers"] == ["anything"]


def test_the_office_edits_how_questions_travel(engine, ids):
    api = TestClient(create_app(engine, password="open sesame"))
    seen = api.get("/office/asking").json()
    assert [r["kind"] for r in seen["default"]] == ["lead", "captain", "you"]
    assert "money" in seen["questions"] and "urgent" in seen["reach"]
    changed = api.post("/office/admin/asking/default", headers=KEY,
                       json={"path": [{**LEAD, "answers": ["code"]}, CAP, YOU]})  # fmt: skip
    assert changed.status_code == 200
    alpha = next(t for t in api.get("/office/asking").json()["teams"] if t["team"] == "Alpha")
    assert not alpha["own"] and alpha["path"][0]["answers"] == ["code"]
    own = api.post(f"/office/admin/teams/{ids.alpha}/asking", headers=KEY,
                   json={"path": [CAP, {**YOU, "reach": "urgent"}]})  # fmt: skip
    assert own.json()["own"] and own.json()["path"][-1]["reach"] == "urgent"
    bad = api.post(f"/office/admin/teams/{ids.alpha}/asking", headers=KEY, json={"path": [LEAD]})
    assert bad.status_code == 409
