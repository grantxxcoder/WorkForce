"""How a task travels: an ordered path the owner writes, kept by code."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import _role, writes
from workforce import flow, staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import Board, BoardError
from workforce.models import Agent, Question, Role, Task, TaskStatus, Team
from workforce.owner import OwnerDesk
from workforce.seed import seed

S = TaskStatus
KEY = {PASSWORD_HEADER: "open sesame"}
W, Q, L, Y = (flow._core(kind) for kind in (flow.WORK, flow.QA, flow.LEAD, flow.SIGNOFF))
DOCS = {"kind": "do", "role": "Documenter", "does": "Update the docs."}


def path(*middle):
    """The four steps always there, with the team's own between QA/the Lead and sign-off
    as given. Pass core steps to put them elsewhere."""
    rows = list(middle)
    kinds = [row["kind"] for row in rows]
    if flow.QA not in kinds and flow.LEAD not in kinds:
        rows = [Q, L, *rows]
    return [W, *rows, Y]


def staffed(engine, ids, rows, **people) -> None:
    """A Documenter (Dot) and a Security reviewer (Sam) on Alpha, and the path given."""
    with Session(engine) as session:
        alpha = session.get_one(Team, ids.alpha)
        alpha.max_agents = 8
        session.add(alpha)
        session.commit()
        seed(session, {
            "roles": [
                _role("Documenter", allowed_tools=["Read", "Edit", "Write"],
                      write_scope=["docs/*"]),
                _role("Security", allowed_tools=["Read"], write_scope=[]),
            ],
            "agents": [
                {"name": "Dot", "role": "Documenter", "team": "Alpha"},
                {"name": "Sam", "role": "Security", "team": "Alpha"},
            ],
        })  # fmt: skip
        flow.set_team_path(session, ids.alpha, rows)
        session.commit()


def start(harness, ids, title="Add a greeting", urgent=False) -> int:
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title=title, created_by="owner")
        task.urgent = urgent
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, S.READY, actor="owner")
        session.commit()
        return task.id


def test_a_documenter_works_on_the_same_branch_just_before_sign_off(harness, ids):
    staffed(harness.engine, ids, path(DOCS))
    harness.runner.script("Ada", writes("src/greet.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")

    def documents(request):
        assert (request.worktree / "src/greet.py").exists(), "it builds on the work's branch"
        assert "Update the docs." in request.prompt and "on task #1" in request.prompt
        return writes("docs/greet.md", "Documented it.")(request)

    harness.runner.script("Dot", documents)
    task_id = start(harness, ids)
    harness.drain()

    assert harness.runner.order == ["Ada", "Quinn", "Lena", "Dot"]
    work = harness.task(task_id)
    assert work.status is S.AWAITING_SIGNOFF
    with Session(harness.engine) as session:
        [part] = session.exec(select(Task).where(Task.step_of == task_id)).all()
        assert (part.status, part.branch, part.pr_url) == (S.DONE, work.branch, work.pr_url)
    assert len(harness.pulls) == 1, "one pull request for the work and its steps"


def test_the_order_is_the_teams_qa_and_the_lead_can_move_or_go(harness, ids):
    # The Lead first, then the Documenter, then QA.
    staffed(harness.engine, ids, path(L, DOCS, Q))
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Dot", writes("docs/a.md"))
    harness.runner.script("Quinn", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert harness.runner.order == ["Ada", "Lena", "Dot", "Quinn"]
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF

    # No Lead at all.
    with Session(harness.engine) as session:
        flow.set_team_path(session, ids.alpha, path(Q, {**L, "on": False}))
        session.commit()
    harness.runner.script("Ada", writes("src/b.py"))
    harness.runner.script("Quinn", "APPROVE")
    second = start(harness, ids, "Second")
    harness.drain()
    assert harness.runner.order[4:] == ["Ada", "Quinn"]
    assert harness.task(second).status is S.AWAITING_SIGNOFF


def test_steps_run_again_after_a_send_back(harness, ids):
    staffed(harness.engine, ids, path(DOCS, Q, L))
    harness.runner.script("Ada", writes("src/a.py"), writes("src/a.py", content="v2\n"))
    harness.runner.script("Dot", writes("docs/a.md"), writes("docs/a.md", content="v2\n"))
    harness.runner.script("Quinn", "CHANGES: Use v2", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert harness.runner.order == ["Ada", "Dot", "Quinn", "Ada", "Dot", "Quinn", "Lena"]
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF


def test_a_check_can_send_work_back_to_an_earlier_step_or_stop_to_ask(harness, ids):
    docs = {**DOCS, "id": "docs"}
    review = {"kind": "check", "role": "Security", "does": "Look for leaked secrets.",
              "on_fail": "docs"}  # fmt: skip
    staffed(harness.engine, ids, path(docs, review))
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Dot", writes("docs/a.md"), writes("docs/a.md", content="v2\n"))

    harness.runner.script("Sam", "CHANGES: The docs show a real key", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert harness.runner.order == ["Ada", "Quinn", "Lena", "Dot", "Sam", "Dot", "Sam"]
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF
    assert "Look for leaked secrets." in harness.runner.requests_for("Sam")[0].prompt
    with Session(harness.engine) as session:
        second_part = session.exec(select(Task).where(Task.step_of == task_id)).all()[-1]
        assert "The docs show a real key" in second_part.description

    # This time a failed check stops the work and asks.
    with Session(harness.engine) as session:
        flow.set_team_path(session, ids.alpha, path({**review, "on_fail": "ask"}))
        session.commit()
    harness.runner.script("Ada", writes("src/b.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Sam", "CHANGES: A key in the code")
    asked = start(harness, ids, "Second")
    harness.drain()
    assert harness.task(asked).status is S.BLOCKED
    with Session(harness.engine) as session:
        question = session.exec(select(Question).where(Question.task_id == asked)).one()
        assert "A key in the code" in question.text


def test_steps_alongside_each_other_both_finish_before_the_work_goes_on(harness, ids):
    review = {"kind": "check", "role": "Security", "does": "Check it.", "with_above": True}
    staffed(harness.engine, ids, path(DOCS, review))
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Dot", writes("docs/a.md"))
    harness.runner.script("Sam", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert sorted(harness.runner.order[3:]) == ["Dot", "Sam"]
    work = harness.task(task_id)
    assert work.status is S.AWAITING_SIGNOFF and work.steps_running == []


def test_conditions_decide_whether_a_step_is_done(harness, ids):
    only_urgent = {**DOCS, "when": {"if": "urgent"}}
    staffed(harness.engine, ids, path(only_urgent))
    harness.runner.script("Ada", writes("src/a.py"), writes("src/b.py"))
    harness.runner.script("Quinn", "APPROVE", "APPROVE")
    harness.runner.script("Lena", "APPROVE", "APPROVE")
    harness.runner.script("Dot", writes("docs/b.md"))
    calm = start(harness, ids, "Calm")
    harness.drain()
    assert "Dot" not in harness.runner.order and harness.task(calm).status is S.AWAITING_SIGNOFF
    start(harness, ids, "Broken", urgent=True)
    harness.drain()
    assert harness.runner.order[-1] == "Dot"

    task = Task(project_id=1, team_id=1, title="Fix the login page", created_by="x")
    files = ["src/auth/login.py", "README.md"]
    assert flow._holds(task, "files", "src/auth", files)
    assert flow._holds(task, "files", "*.md", files)
    assert not flow._holds(task, "no_files", "src/auth", files)
    assert flow._holds(task, "docs", "", files) and flow._holds(task, "code", "", files)
    assert not flow._holds(task, "code", "", ["README.md"])
    assert flow._holds(task, "few", "2", files) and not flow._holds(task, "many", "2", files)
    assert flow._holds(task, "title", "LOGIN", files)


def test_a_step_nobody_can_do_is_skipped_and_a_dropped_step_lets_the_work_go_on(harness, ids):
    with Session(harness.engine) as session:
        seed(session, {"roles": [_role("Documenter")]})
        flow.set_team_path(session, ids.alpha, path(DOCS))
        session.commit()
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF, "no Documenter on the team"

    staffed(harness.engine, ids, path(DOCS))
    harness.runner.script("Ada", writes("src/b.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Dot", "QUESTION: Which docs?")
    second = start(harness, ids, "Second")
    harness.drain()
    assert harness.task(second).status is S.IN_STEP
    with Session(harness.engine) as session:
        part = session.exec(select(Task).where(Task.step_of == second)).one()
        OwnerDesk(session).cancel(part.id, "Not needed")
        session.commit()
    assert harness.task(second).status is S.AWAITING_SIGNOFF


def test_work_already_started_keeps_its_path(harness, ids):
    staffed(harness.engine, ids, path(DOCS))
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Dot", "QUESTION: Which docs?")
    task_id = start(harness, ids)
    harness.drain()
    with Session(harness.engine) as session:
        flow.set_team_path(session, ids.alpha, None)  # back to the workspace's, no Documenter
        session.commit()
        assert [row["kind"] for row in harness.task(task_id).path].count("do") == 1


def test_paths_written_before_the_list_editor_still_work(engine, ids):
    old = [
        {"id": "w", "role": "QA", "at": "after_work", "does": "Test it."},
        {"id": "d", "role": "Documenter", "at": "before_signoff", "does": "Docs."},
    ]
    assert [row["id"] for row in flow.upgrade(old)] == ["work", "w", "qa", "lead", "d", "signoff"]
    with Session(engine) as session:
        team = session.get_one(Team, ids.alpha)
        team.flow = old
        task = Board(session).create_task(team_id=ids.alpha, title="Old", created_by="owner")
        task.status, task.steps_done = S.IN_QA, ["w"]
        flow._start(session, task)
        assert task.steps_done == ["w", "work", "qa"], "it is past what came before QA"


def test_a_path_is_checked(engine, ids):
    with Session(engine) as session:
        for rows, said in [
            ([W, Q, L], "exactly one"),
            ([Q, W, L, Y], "first"),
            ([W, Q, Y, L], "last"),
            (path({"kind": "do", "role": "Nobody", "does": "x"}), "no role called"),
            (path({"kind": "do", "role": "QA", "does": " "}), "Say what"),
            (path({**DOCS, "role": "QA", "with_above": True}), "alongside"),
            (path({"kind": "check", "role": "QA", "does": "x", "on_fail": "nowhere"}), "back to"),
            (path({"kind": "do", "role": "QA", "does": "x", "when": {"if": "files"}}), "say which"),
            (path({"kind": "do", "role": "QA", "does": "x", "when": {"if": "few", "value": "a"}}),
             "whole number"),
            (path(*[{"kind": "do", "role": "QA", "does": "x"}] * (flow.MAX_STEPS + 1)), "at most"),
        ]:  # fmt: skip
            with pytest.raises(BoardError, match=said):
                flow.clean_path(session, rows)


def test_the_office_edits_paths_for_the_workspace_and_its_teams(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    seen = api.get("/office/flows").json()
    assert [row["kind"] for row in seen["default"]] == ["work", "qa", "lead", "signoff"]
    assert {team["team"] for team in seen["teams"]} >= {"Alpha"}
    assert "urgent" in seen["conditions"] and "QA" in seen["roles"]

    test = {"kind": "do", "role": "QA", "does": "Write a test for it."}
    default = api.post("/office/admin/flows/default", headers=KEY, json={"path": path(test)})
    assert default.status_code == 200
    alpha = next(t for t in api.get("/office/flows").json()["teams"] if t["team"] == "Alpha")
    assert not alpha["own"] and alpha["path"][3]["does"] == "Write a test for it."

    bad = api.post(f"/office/admin/teams/{ids.alpha}/flow", headers=KEY, json={"path": [W]})
    assert bad.status_code == 409

    made = api.post(f"/office/admin/teams/{ids.alpha}/flow/documenter", headers=KEY).json()
    assert made["hired"] and made["own"]
    assert [row.get("role") for row in made["path"]][-2] == "Documenter"
    assert made["path"][-2]["staffed"]
    again = api.post(f"/office/admin/teams/{ids.alpha}/flow/documenter", headers=KEY).json()
    assert again["hired"] is None and again["path"] == made["path"], "twice changes nothing"

    with Session(engine) as session:
        [copy] = staffing.copy_team(session, staffing.Overlay(saved), template_id=ids.alpha,
                                    count=1, project_id=ids.project, name="Gamma")  # fmt: skip
        assert copy.flow == session.get_one(Team, ids.alpha).flow
        with_flow = session.get_one(Team, ids.alpha)
        with_flow.flow = []
        session.add(with_flow)
        session.commit()
        from tests.conftest import fresh_seed

        seed(session, fresh_seed())
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        assert session.get_one(Team, ids.alpha).flow[-2]["role"] == "Documenter"
        documenters = session.exec(
            select(Agent).join(Role).where(Role.name == "Documenter", Agent.team_id == ids.alpha)
        ).all()
        assert len(documenters) == 1

    follow = api.post(f"/office/admin/teams/{ids.alpha}/flow", headers=KEY, json={"path": None})
    assert not follow.json()["own"]


def test_the_chat_lists_a_teams_path_in_order(engine, ids):
    from tests.test_chat import FakeGitHub
    from workforce.chat.commands import OwnerCommands

    with Session(engine) as session:
        seed(session, {"roles": [_role("Documenter")]})
        flow.set_team_path(
            session, ids.alpha,
            path({**DOCS, "when": {"if": "docs"}}, {"kind": "check", "role": "QA",
                  "does": "Try it.", "with_above": True, "on_fail": "ask"}),
        )  # fmt: skip
        said = OwnerCommands(session, FakeGitHub()).handle("/flow Alpha")
    assert said.splitlines()[1:7] == [
        "1. The work",
        "2. QA checks and reviews it - if it fails: back to the work",
        "3. The Lead approves it - if it fails: back to the work",
        "4. Documenter: Update the docs. (only if docs changed)",
        "   and at the same time: QA: Try it. - if it fails: stop and ask",
        "5. You sign off and merge",
    ]
