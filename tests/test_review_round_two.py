"""The second round of review on the flows: workspaces kept apart, plans answered once,
checks never skipped with QA, steps that finish exactly once, and deletions that refuse."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import _role, writes
from workforce import asking, deletion, engagement, flow, handoffs, intake, staffing, workspaces
from workforce.agents.protocol import Verdict
from workforce.agents.runner import AgentOutcome
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import Board, BoardError
from workforce.chain import ChainOfCommand
from workforce.models import (
    Agent,
    Brief,
    EngagementRule,
    Notification,
    PlanStatus,
    Role,
    Task,
    TaskStatus,
    Team,
    Transcript,
)
from workforce.notifications import Notifier
from workforce.owner import OwnerDesk
from workforce.seed import seed
from workforce.workflows.review import Review

S = TaskStatus
KEY = {PASSWORD_HEADER: "open sesame"}
W, Q, L, Y = (flow._core(kind) for kind in (flow.WORK, flow.QA, flow.LEAD, flow.SIGNOFF))


def start(harness, ids, title="Add a greeting") -> int:
    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title=title, created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, S.READY, actor="owner")
        session.commit()
        return task.id


def personal(harness, ids, monkeypatch):
    """A second workspace on its own key, with a copy of Alpha as its team."""
    monkeypatch.setenv("WORKFORCE_CLAUDE_KEY_P", "sk-test")
    with Session(harness.engine) as session:
        space, _, team = workspaces.create(
            session, staffing.Overlay(None), name="Personal", credential="P",
            team_name="Argo", template_id=ids.alpha, project_id=ids.project,
        )  # fmt: skip
        session.commit()
        return space.id, team.id


# ---------------------------------------------------------------- workspaces kept apart


def test_advice_is_paid_by_the_asking_workspace_and_reads_its_project(harness, ids, monkeypatch):
    space, argo = personal(harness, ids, monkeypatch)
    with Session(harness.engine) as session:
        # The Architect is the host's and on no team: it serves every workspace.
        wren = {"name": "Wren", "role": "Architect", "kind": "architect"}
        seed(session, {"roles": [_role("Architect", allowed_tools=["Read"])], "agents": [wren]})
        look = {"kind": "advise", "role": "Architect", "does": "Sketch the design."}
        core = [intake._core(kind) for kind in (intake.PLAN, intake.APPROVE, intake.ASSIGN)]
        intake.set_team_path(session, argo, [intake._core(intake.ARRIVES), look, *core])
        lead = session.exec(select(Agent).where(Agent.team_id == argo, Agent.kind == "lead")).one()
        session.add(Brief(team_id=argo, text="Add a greeting", created_by="you"))
        session.commit()
        lead_name = lead.name
    seen = []

    def reads_the_project(request):
        seen.append((request.worktree / "README.md").exists())
        advice = {"notes": [], "team_notes": [], "advice": "Keep it in one module."}
        return AgentOutcome(ok=True, summary="ok", structured=advice)

    harness.runner.script("Wren", reads_the_project)
    harness.runner.script(lead_name, json.dumps({"decision": "none", "reason": "Done already",
                                                 "tasks": [], "question": ""}))  # fmt: skip
    harness.drain(until=lambda: bool(harness.runner.requests_for(lead_name)))
    with Session(harness.engine) as session:
        wren = session.exec(select(Agent).where(Agent.name == "Wren")).one()
        run = session.exec(select(Transcript).where(Transcript.agent_id == wren.id)).one()
        assert run.charged_to == space, "on the Personal key, not the host's"
    assert seen == [True], "it read the Personal team's project"


def test_a_question_never_reaches_another_workspaces_agent(harness, ids, monkeypatch):
    _, argo = personal(harness, ids, monkeypatch)
    with Session(harness.engine) as session:
        seed(session, {"roles": [_role("Tester")]})
        tester = session.exec(select(Role).where(Role.name == "Tester")).one()
        argo_team = session.get_one(Team, argo)
        argo_team.max_agents = 9
        session.add(Agent(name="Tess", role_id=tester.id, team_id=argo))
        step = {"kind": "role", "role": "Tester", "answers": ["anything"]}
        asking.set_team_path(session, ids.alpha, [step, asking._core(asking.LEAD),
                                                  asking._core(asking.YOU)])  # fmt: skip
        session.commit()
        ada = session.get_one(Agent, ids.ada)
        question = ChainOfCommand(session).ask(ada, "Which file?")
        assert question.recipient_id == ids.lena, "Tess is in another workspace"


def test_turning_qa_off_still_runs_the_projects_checks(harness, ids, monkeypatch):
    with Session(harness.engine) as session:
        flow.set_team_path(session, ids.alpha, [W, {**Q, "on": False}, L, Y])
        session.commit()
    harness.runner.script("Ada", writes("src/a.py"), writes("src/a.py", content="v2\n"))
    harness.runner.script("Lena", "APPROVE")
    from workforce.workflows import review

    results = iter([review._Gate(False, "lint failed"), review._Gate(True, "every check passed")])
    monkeypatch.setattr(Review, "_run_checks", lambda self, task, project: next(results))
    task_id = start(harness, ids)
    harness.drain()
    assert harness.runner.order == ["Ada", "Ada", "Lena"], "checks, not a reviewer"
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF
    assert "lint failed" in harness.runner.requests_for("Ada")[1].prompt


def test_a_qa_verdict_after_the_task_moved_on_changes_nothing(harness, ids):
    harness.runner.script("Ada", writes("src/a.py"))

    def moves_it_meanwhile(request):
        with Session(harness.engine) as session:
            task = session.exec(select(Task)).one()
            task.status = S.BLOCKED
            session.add(task)
            session.commit()
        verdict = {"notes": [], "team_notes": [], "decision": "approve", "report": "ok",
                   "checks": []}  # fmt: skip
        assert Verdict.model_validate(verdict)
        return AgentOutcome(ok=True, summary="ok", structured=verdict)

    harness.runner.script("Quinn", moves_it_meanwhile)
    task_id = start(harness, ids)
    harness.drain()
    assert harness.task(task_id).status is S.BLOCKED


# ---------------------------------------------------------------- plans


def plan(*tasks, files=None):
    return json.dumps({"tasks": [
        {"title": t, "description": t, "assignee": who, "files": files or [f"src/{i}.py"]}
        for i, (t, who) in enumerate(tasks)
    ]})  # fmt: skip


def staged(harness, ids, **approve):
    with Session(harness.engine) as session:
        on = {**intake._core(intake.APPROVE), "on": True, **approve}
        intake.set_team_path(session, ids.alpha, [intake._core(intake.ARRIVES),
                                                  intake._core(intake.PLAN), on,
                                                  intake._core(intake.ASSIGN)])  # fmt: skip
        brief = OwnerDesk(session).brief_team(ids.alpha, "Add a greeting")
        session.commit()
        return brief.id


def test_a_redone_plan_of_the_same_size_waits_and_an_old_yes_is_refused(harness, ids):
    brief_id = staged(harness, ids)
    harness.runner.script("Lena", plan(("One", "Ada")), plan(("Other", "Ada")))
    harness.drain(until=lambda: bool(harness.runner.requests_for("Lena")))
    with Session(harness.engine) as session:
        OwnerDesk(session).redo_plan(brief_id, "Do it another way", plan_round=1)
        session.commit()
    harness.drain(until=lambda: len(harness.runner.requests_for("Lena")) == 2)
    with Session(harness.engine) as session:
        brief = session.get_one(Brief, brief_id)
        assert brief.status is PlanStatus.AWAITING_APPROVAL and brief.plan_round == 2
        keys = {n.dedupe_key for n in session.exec(select(Notification))}
        assert {f"plan:{brief_id}.1", f"plan:{brief_id}.2"} <= keys
        with pytest.raises(BoardError, match="replaced by a newer one"):
            OwnerDesk(session).approve_plan(brief_id, plan_round=1)
        assert len(OwnerDesk(session).approve_plan(brief_id, plan_round=2)) == 1
        session.commit()
    with Session(harness.engine) as session, pytest.raises(BoardError, match="no plan waiting"):
        OwnerDesk(session).approve_plan(brief_id)


def test_task_rules_count_the_tasks_after_the_work_is_shared_out(harness, ids):
    with Session(harness.engine) as session:
        alpha = session.get_one(Team, ids.alpha)
        alpha.max_agents = 8
        session.add(alpha)
        session.commit()
        seed(session, {
            "roles": [_role("Documenter", allowed_tools=["Read", "Edit"], write_scope=["docs/*"])],
            "agents": [{"name": "Dot", "role": "Documenter", "team": "Alpha"}],
        })  # fmt: skip
        session.commit()
    brief_id = staged(harness, ids, when={"if": "many_tasks", "value": "1"})
    both = plan(("Code and docs", "Ada"), files=["src/a.py", "docs/a.md"])
    harness.runner.script("Lena", both)
    harness.drain(until=lambda: bool(harness.runner.requests_for("Lena")))
    with Session(harness.engine) as session:
        tasks = session.exec(select(Task).where(Task.brief_id == brief_id)).all()
        assert len(tasks) == 2 and {t.status for t in tasks} == {S.BACKLOG}
        assert session.get_one(Brief, brief_id).status is PlanStatus.AWAITING_APPROVAL


# ---------------------------------------------------------------- steps finishing once


def test_checks_saved_without_keys_get_keys_and_finish(harness, ids):
    with Session(harness.engine) as session:
        seed(session, {"roles": [_role("Security")]})
        alpha = session.get_one(Team, ids.alpha)
        alpha.max_agents = 8
        session.add(alpha)
        session.commit()
        seed(session, {"agents": [{"name": "Sam", "role": "Security", "team": "Alpha"}]})
        flow.set_team_path(session, ids.alpha, [W, Q, L, {"kind": "check", "role": "Security",
                                                          "does": "Look."}, Y])  # fmt: skip
        session.commit()
    harness.runner.script("Ada", writes("src/a.py"))
    harness.runner.script("Quinn", "APPROVE")
    harness.runner.script("Lena", "APPROVE")
    harness.runner.script("Sam", "APPROVE")
    task_id = start(harness, ids)
    harness.drain(until=lambda: harness.task(task_id).status is S.IN_STEP)
    with Session(harness.engine) as session:
        task = session.get_one(Task, task_id)
        task.steps_running = [{k: v for k, v in slot.items() if k != "key"}
                              for slot in task.steps_running]  # fmt: skip
        session.add(task)
        session.commit()
    harness.drain()
    assert harness.task(task_id).status is S.AWAITING_SIGNOFF


def test_old_extra_steps_keep_apart_from_each_other_and_from_qa():
    old = [{"id": "qa", "role": "QA", "at": "after_work", "does": "a"},
           {"id": "qa-step", "role": "QA", "at": "after_work", "does": "b"}]  # fmt: skip
    ids_ = [row["id"] for row in flow.upgrade(old)]
    assert ids_ == ["work", "qa-step-2", "qa-step", "qa", "lead", "signoff"]


# ---------------------------------------------------------------- deleting a role


def test_a_role_is_not_deleted_while_it_is_needed(harness, ids):
    with Session(harness.engine) as session:
        qa = session.exec(select(Role).where(Role.name == "QA")).one()
        assert "nobody to review" in deletion.role_blockers(session, qa.id)
        seed(session, {"roles": [_role("Writer")]})
        writer = session.exec(select(Role).where(Role.name == "Writer")).one()
        flow.set_team_path(session, ids.alpha, [W, Q, L, {"kind": "do", "role": "Writer",
                                                          "does": "x"}, Y])  # fmt: skip
        assert "Alpha's how a task travels" in deletion.role_blockers(session, writer.id)
        flow.set_team_path(session, ids.alpha, None)
        flow.set_workspace_path(session, None, [W, Q, L, {"kind": "do", "role": "Writer",
                                                          "does": "x"}, Y])  # fmt: skip
        assert "default how a task travels" in deletion.role_blockers(session, writer.id)
        # A check waiting on an agent with the role.
        task = Board(session).create_task(team_id=ids.alpha, title="t", created_by="you")
        task.status, task.steps_running = S.IN_STEP, [{"step": "s", "agent": ids.bo, "key": "k"}]
        session.add(task)
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        assert "still going on" in deletion.role_blockers(session, engineer.id)


def test_a_role_made_again_on_purpose_survives_a_re_seed(tmp_path):
    overlay = staffing.Overlay(tmp_path / "office.toml")
    overlay.add("deleted_roles", {"name": "Documenter"})
    from workforce.db import init_db, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    init_db(engine)
    with Session(engine) as session:
        staffing.add_role(session, overlay, dict(flow.DOCUMENTER))
        session.commit()
    assert "deleted_roles" not in overlay.read() or not overlay.read()["deleted_roles"]


# ---------------------------------------------------------------- the rest


def test_rules_reach_whoever_each_kind_of_question_goes_to(engine, ids):
    with Session(engine) as session:
        asking.set_team_path(session, ids.alpha, [
            {**asking._core(asking.LEAD), "answers": ["money"]},
            asking._core(asking.CAPTAIN), asking._core(asking.YOU),
        ])  # fmt: skip
        session.add(EngagementRule(source=f"agent:{ids.ada}", target=f"agent:{ids.lena}",
                                   guidance="Check the budget sheet."))  # fmt: skip
        session.commit()
        said = engagement.guidance_for(session, session.get_one(Agent, ids.ada))
        assert "Check the budget sheet." in said and "money" in said


def test_an_empty_role_list_is_refused_not_read_as_follow(engine, ids):
    with Session(engine) as session:
        with pytest.raises(BoardError, match="at least one role"):
            handoffs.set_team(session, ids.alpha, [])
        assert handoffs.set_team(session, ids.alpha, None).handoffs == {}


def test_a_queued_message_follows_how_you_want_to_hear(engine, ids):
    import datetime

    with Session(engine) as session:
        ada = session.get_one(Agent, ids.ada)
        asking.set_team_path(session, ids.alpha, [{**asking._core(asking.LEAD), "on": False},
                                                  asking._core(asking.YOU)])  # fmt: skip
        question = ChainOfCommand(session).ask(ada, "Which file?")
        notifier = Notifier(session, notify_from=datetime.time(0), notify_until=datetime.time(1),
                            timezone="UTC")  # fmt: skip
        notifier.collect()
        [note] = session.exec(select(Notification).where(Notification.question_id == question.id))
        assert not note.urgent
        asking.set_team_path(
            session,
            ids.alpha,
            [
                {**asking._core(asking.LEAD), "on": False},
                {**asking._core(asking.YOU), "reach": "urgent"},
            ],
        )
        notifier.collect()
        assert note.urgent
        asking.set_team_path(
            session,
            ids.alpha,
            [
                {**asking._core(asking.LEAD), "on": False},
                {**asking._core(asking.YOU), "reach": "inbox"},
            ],
        )
        notifier.collect()
        assert not session.exec(
            select(Notification).where(Notification.question_id == question.id)
        ).all()


def test_team_choices_survive_a_re_seed_by_team_name(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    api.post(f"/office/admin/teams/{ids.alpha}/asking", headers=KEY,
             json={"path": [asking._core(asking.CAPTAIN), asking._core(asking.YOU)]})  # fmt: skip
    api.post("/office/admin/handoffs/default", headers=KEY, json={"captain_briefs": [ids.beta]})
    stored = {row["prefix"]: json.loads(row["value"])
              for row in staffing.Overlay(saved).read()["workspace_settings"]}  # fmt: skip
    assert stored["handoffs"]["captain_briefs"] == ["team:Beta"], "kept by name, not by id"
    with Session(engine) as session:
        alpha = session.get_one(Team, ids.alpha)
        alpha.asking = []
        session.add(alpha)
        session.commit()
        staffing.apply_overlay(session, staffing.Overlay(saved))
        session.commit()
        assert session.get_one(Team, ids.alpha).asking[0]["kind"] == "captain"
        assert handoffs.workspace_lists(session, None)["captain_briefs"] == [ids.beta]
    overlay = staffing.Overlay(saved)
    overlay.add("workspace_settings", {"name": "flow|Blue", "prefix": "flow", "person": "Blue",
                                       "value": "[]"})  # fmt: skip
    overlay.rename_person("Blue", "Green")
    assert any(row["name"] == "flow|Green" for row in overlay.read()["workspace_settings"])
