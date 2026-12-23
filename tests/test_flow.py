"""A team's flow: extra steps at set points, done on the work's own branch, by code."""

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import _role, writes
from workforce import flow, staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import Board, BoardError
from workforce.models import Agent, Role, Task, TaskStatus, Team
from workforce.owner import OwnerDesk
from workforce.seed import seed

S = TaskStatus
KEY = {PASSWORD_HEADER: "open sesame"}


def with_documenter(engine, ids, *steps) -> None:
    with Session(engine) as session:
        seed(session, {
            "roles": [_role("Documenter", allowed_tools=["Read", "Edit", "Write"],
                            write_scope=["docs/*"])],
            "agents": [{"name": "Dot", "role": "Documenter", "team": "Alpha"}],
        })  # fmt: skip
        flow.set_steps(session, ids.alpha, list(steps))
        session.commit()


def start(harness, ids, title="Add a greeting") -> int:
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title=title, created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, S.READY, actor="owner")
        session.commit()
        return task.id


DOCS = {"role": "Documenter", "at": flow.BEFORE_SIGNOFF, "does": "Update the docs."}


def test_a_documenter_works_on_the_same_branch_just_before_sign_off(harness, ids):
    with_documenter(harness.engine, ids, DOCS)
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
    assert work.status is S.AWAITING_SIGNOFF and work.steps_done == ["before-signoff-documenter"]
    with Session(harness.engine) as session:
        [part] = session.exec(select(Task).where(Task.step_of == task_id)).all()
        assert (part.status, part.branch, part.pr_url) == (S.DONE, work.branch, work.pr_url)
    assert len(harness.pulls) == 1, "one pull request for the work and its steps"


def test_steps_run_at_their_point_and_again_after_a_send_back(harness, ids):
    with_documenter(harness.engine, ids, {**DOCS, "at": flow.AFTER_WORK})
    harness.runner.script("Ada", writes("src/a.py"), writes("src/a.py", content="v2\n"))
    harness.runner.script("Dot", writes("docs/a.md"), writes("docs/a.md", content="v2\n"))
    harness.runner.script("Quinn", "CHANGES: Use v2", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert harness.runner.order == ["Ada", "Dot", "Quinn", "Ada", "Dot", "Quinn", "Lena"]
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF


def test_a_step_nobody_can_do_is_skipped_and_a_dropped_step_lets_the_work_go_on(harness, ids):
    with Session(harness.engine) as session:
        seed(session, {"roles": [_role("Documenter")]})
        flow.set_steps(session, ids.alpha, [DOCS])
        session.commit()
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    task_id = start(harness, ids)
    harness.drain()
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF, "no Documenter on the team"

    with_documenter(harness.engine, ids, DOCS)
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


def test_a_flow_is_checked_kept_copied_and_the_tutorial_sets_up_a_documenter(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    bad = api.post(f"/office/admin/teams/{ids.alpha}/flow", headers=KEY,
                   json={"steps": [{"role": "Nobody", "at": "after_work", "does": "x"}]})  # fmt: skip
    assert bad.status_code == 409 and "no role called" in bad.json()["detail"]

    made = api.post(f"/office/admin/teams/{ids.alpha}/flow/documenter", headers=KEY).json()
    assert made["hired"] and [s["role"] for s in made["steps"]] == ["Documenter"]
    assert made["steps"][0]["at"] == flow.BEFORE_SIGNOFF and made["steps"][0]["staffed"]
    again = api.post(f"/office/admin/teams/{ids.alpha}/flow/documenter", headers=KEY).json()
    assert again["hired"] is None and len(again["steps"]) == 1, "doing it twice changes nothing"
    assert api.get(f"/office/teams/{ids.alpha}/flow").json()["steps"] == again["steps"]

    with Session(engine) as session:
        [copy] = staffing.copy_team(session, staffing.Overlay(saved), template_id=ids.alpha,
                                    count=1, project_id=ids.project, name="Gamma")  # fmt: skip
        assert copy.flow == session.get_one(Team, ids.alpha).flow
        with_flow = session.get_one(Team, ids.alpha)
        with_flow.flow = []
        session.add(with_flow)
        session.commit()
        # A re-seed brings back the role, the Documenter and the flow from the office file.
        from tests.conftest import fresh_seed

        seed(session, fresh_seed())
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        assert session.get_one(Team, ids.alpha).flow[0]["role"] == "Documenter"
        assert session.exec(select(Role).where(Role.name == "Documenter")).one()
        documenters = session.exec(
            select(Agent).join(Role).where(Role.name == "Documenter", Agent.team_id == ids.alpha)
        ).all()
        assert len(documenters) == 1
    with Session(engine) as session, __import__("pytest").raises(BoardError):
        flow.set_steps(session, ids.alpha, [DOCS] * (flow.MAX_STEPS + 1))


def test_the_chat_lists_a_teams_flow_in_order(engine, ids):
    from tests.test_chat import FakeGitHub
    from workforce.chat.commands import OwnerCommands

    with_documenter(engine, ids, DOCS, {"role": "QA", "at": flow.AFTER_WORK, "does": "Test it."})
    with Session(engine) as session:
        said = OwnerCommands(session, FakeGitHub()).handle("/flow Alpha")
    assert said.splitlines()[1:6] == [
        "1. The work, by the task's own worker",
        "2. QA: Test it.",
        "3. QA: checks and review",
        "4. The Lead approves",
        "5. Documenter: Update the docs.",
    ]
