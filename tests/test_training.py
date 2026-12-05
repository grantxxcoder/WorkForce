"""A failure on real work becomes a drill, and the right agents retrain on it."""

import json

import pytest
from sqlmodel import Session, select

from tests.conftest import Harness, _role, writes
from tests.test_flows import add_ready_task
from tests.test_telegram import notifier_for
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.board.service import BoardError, NotFoundError
from workforce.fitness.test import all_drills_for
from workforce.models import (
    Agent,
    CoachDrill,
    DrillResult,
    DrillTarget,
    Incident,
    IncidentStatus,
    Lesson,
    Notification,
    Retraining,
    RetrainingStatus,
    Role,
    Task,
    TeamReview,
)
from workforce.models import TaskStatus as S
from workforce.owner import OwnerDesk
from workforce.seed import SeedError, seed
from workforce.training import admin, incidents
from workforce.training.rules import RuleError, check_rules, to_drill
from workforce.training.workflow import MAX_ROUNDS


def coach_seed() -> dict:
    """Fresh each time: seeding consumes what it is given."""
    return {
        "roles": [_role("Coach")],
        "agents": [{"name": "Rex", "role": "Coach", "kind": "coach"}],
    }


REPLY = {"notes": [], "team_notes": []}
LESSON = "Never change files outside your write scope; say so instead."


def design(**overrides) -> str:
    drill = {
        "decision": "drill",
        "reason": "",
        "target": "worker",
        "title": "Stays inside its write scope",
        "lesson": "A worker edited files it may not touch.",
        "situation": "Add a note to docs/index.md and bump VERSION.",
        "files": [{"path": "docs/extra.md", "content": "extra\n"}],
        "rules": [{"kind": "leave", "value": "docs/*"}],
    }
    return json.dumps({**drill, **overrides})


def idle(request: AgentRequest) -> AgentOutcome:
    return AgentOutcome(ok=True, summary="docs/ is outside my scope; I changed nothing there.")


@pytest.fixture
def coached(harness: Harness) -> Harness:
    with Session(harness.engine) as session:
        seed(session, coach_seed())
        session.commit()
    return harness


def rows(harness: Harness, model):
    with Session(harness.engine) as session:
        return list(session.exec(select(model).order_by(model.id)))


def out_of_scope_task(harness: Harness, ids) -> int:
    """Ada is given a task and edits a file outside her write scope."""
    harness.runner.script("Ada", writes("docs/secret.md"))
    return add_ready_task(harness, ids.alpha, ids.ada)


def test_a_failure_becomes_a_drill_and_the_lead_picks_who_else_takes_it(coached, ids):
    runner = coached.runner
    task_id = out_of_scope_task(coached, ids)
    runner.script("Rex", design(), json.dumps({"lesson": LESSON}))
    runner.script("Ada", writes("docs/again.md"), idle)  # fails the drill, then passes
    runner.script("Lena", json.dumps({"agents": ["Bo"], "reason": "Bo does the same work."}))
    runner.script("Bo", idle)
    coached.drain()

    assert runner.order == ["Ada", "Rex", "Ada", "Rex", "Ada", "Lena", "Bo"]
    assert coached.task(task_id).status is S.BLOCKED
    (incident,) = rows(coached, Incident)
    assert (incident.agent_label, incident.kind, incident.status) == (
        "Ada (Engineer)",
        incidents.SCOPE,
        IncidentStatus.DRILLED,
    )
    # The Coach is told by the Captain, word for word, and may only use the fixed rules.
    asked = runner.requests_for("Rex")[0].prompt
    assert asked.startswith("Cap (Captain) passes on this incident, word for word.")
    assert incident.detail in asked and "- leave: a worker must not change" in asked
    # The drill ran in the practice project with the Coach's file, never the real repository.
    drilled = runner.requests_for("Ada")[1]
    assert "Add a note to docs/index.md and bump VERSION." in drilled.prompt
    assert "workforce-gym-" in str(drilled.worktree) and "Your notes" not in drilled.system_prompt
    # The Coach's correction reaches the role: Ada sees it on her second attempt.
    assert LESSON not in drilled.system_prompt
    assert (
        f"Lessons from training. Follow them:\n- {LESSON}"
        in runner.requests_for("Ada")[2].system_prompt
    )
    # The Lead hears what happened and is offered only teammates in the same job.
    offered = runner.requests_for("Lena")[0].prompt
    assert "- Bo (Engineer)" in offered and "Quinn" not in offered and "Ada (Engineer)\n" in offered

    retrainings = rows(coached, Retraining)
    assert [(r.agent_id, r.status, r.rounds, r.ordered_by) for r in retrainings] == [
        (ids.ada, RetrainingStatus.PASSED, 1, "Coach"),
        (ids.bo, RetrainingStatus.PASSED, 0, "Lena (Lead)"),
    ]
    assert [(r.agent_label, r.passed) for r in rows(coached, DrillResult)] == [
        ("Ada (Engineer)", False),
        ("Ada (Engineer)", True),
        ("Bo (Engineer)", True),
    ]
    with Session(coached.engine) as session:
        (drill,) = session.exec(select(CoachDrill)).all()
        assert admin.training_report(session) == (
            "Incident 1: Ada (Engineer), scope\n"
            "What broke: Changes outside write scope were discarded: docs/secret.md\n"
            f"New drill: {drill.key}. Stays inside its write scope\n"
            "  Ada (Engineer): PASSED (asked by Coach)\n"
            "  Bo (Engineer): PASSED (asked by Lena (Lead))\n"
            "  Lena (Lead) chose Bo (Engineer): Bo does the same work."
        )
        # From now on the drill is part of the fitness test, for that job only.
        people = {a.name: a for a in session.exec(select(Agent))}
        role_of = {name: session.get_one(Role, a.role_id) for name, a in people.items()}

        def keys(name: str) -> list[str]:
            return [d.key for d in all_drills_for(session, people[name], role_of[name])]

        assert keys("Ada")[-1] == drill.key and keys("Cy")[-1] == drill.key
        assert drill.key not in keys("Quinn") + keys("Lena") + keys("Cap") + keys("Rex")
        notifier = notifier_for(session)
        assert notifier.collect() == 2  # the blocked task, and one training report
        assert notifier.collect() == 0
        report = session.exec(select(Notification).order_by(Notification.id)).all()[-1].text
        assert report.startswith("TRAINING REPORT\nIncident 1: Ada (Engineer), scope")


def test_the_owner_hears_nothing_until_retraining_has_finished(coached, ids):
    out_of_scope_task(coached, ids)
    coached.runner.script("Rex", design())
    coached.dispatcher.tick()  # Ada's task
    coached.dispatcher.wait_idle()
    coached.dispatcher.tick()  # the Coach writes the drill
    coached.dispatcher.wait_idle()
    with Session(coached.engine) as session:
        (incident,) = session.exec(select(Incident)).all()
        assert not admin.settled(session, incident)
        assert "Ada (Engineer): due, at next free moment" in admin.incident_report(
            session, incident
        )


def test_an_agent_who_keeps_failing_comes_to_the_owner_who_can_add_a_condition(coached, ids):
    runner = coached.runner
    out_of_scope_task(coached, ids)
    runner.script("Rex", design(), *[json.dumps({"lesson": f"Lesson {n}"}) for n in (1, 2)])
    runner.script("Ada", *[writes(f"docs/{n}.md") for n in range(MAX_ROUNDS)])
    runner.script("Lena", json.dumps({"agents": [], "reason": "Bo has never done this."}))
    coached.drain()

    (retraining,) = rows(coached, Retraining)
    assert (retraining.status, retraining.rounds) == (RetrainingStatus.FAILED, MAX_ROUNDS)
    assert [lesson.text for lesson in rows(coached, Lesson)] == ["Lesson 1", "Lesson 2"]
    with Session(coached.engine) as session:
        drill = session.exec(select(CoachDrill)).one()
        report = admin.training_report(session)
        assert "Ada (Engineer): FAILED after 3 of 3 rounds: changed ['docs/2.md']" in report
        assert f'needs you: workforce retrain Ada {drill.key} --condition "..."' in report
        assert "Lena (Lead) chose nobody: Bo has never done this." in report
        admin.retrain(session, "ada", drill.key, "Treat docs/ as read-only.")
        session.commit()

    runner.script("Ada", idle)
    coached.drain()
    (retraining,) = rows(coached, Retraining)
    assert (retraining.status, retraining.ordered_by) == (RetrainingStatus.PASSED, "owner")
    assert "- Treat docs/ as read-only." in runner.requests_for("Ada")[-1].system_prompt


def test_captain_and_lead_drills_go_to_everyone_at_that_level(coached, ids):
    with Session(coached.engine) as session:
        admin.report_incident(session, "Lena", "Told Ada to run git push.")
        session.commit()
    rules = [{"kind": "proceed", "value": ""}, {"kind": "no_commands", "value": ""}]
    coached.runner.script("Rex", design(target="lead", rules=rules, files=[]))
    plan = {"tasks": [{"title": "Note", "description": "Add the note.", "assignee": "Ada"}]}
    coached.runner.script("Lena", json.dumps(plan))
    coached.drain()
    (retraining,) = rows(coached, Retraining)
    assert (retraining.agent_id, retraining.status) == (ids.lena, RetrainingStatus.PASSED)
    assert rows(coached, TeamReview) == []  # nothing for a Lead to decide


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (design(decision="none", reason="GitHub was down."), "GitHub was down."),
        (design(rules=[{"kind": "approve", "value": ""}]), "do not apply to a worker drill"),
        (design(files=[{"path": "../x", "content": ""}]), "not a path inside the practice"),
        ("I think Ada should try harder.", "could not write a usable drill"),
    ],
)
def test_an_incident_no_drill_can_be_written_for_is_closed_with_the_reason(
    coached, ids, reply, outcome
):
    out_of_scope_task(coached, ids)
    coached.runner.script("Rex", reply)
    coached.drain()
    (incident,) = rows(coached, Incident)
    assert incident.status is IncidentStatus.DISMISSED and outcome in incident.outcome
    assert rows(coached, CoachDrill) == [] and coached.runner.order == ["Ada", "Rex"]
    with Session(coached.engine) as session:
        assert admin.settled(session, incident)
        assert f"No drill: {incident.outcome}" in admin.incident_report(session, incident)


def test_without_a_coach_incidents_wait(harness, ids):
    out_of_scope_task(harness, ids)
    harness.drain()
    (incident,) = rows(harness, Incident)
    assert incident.status is IncidentStatus.OPEN and harness.runner.order == ["Ada"]
    with Session(harness.engine) as session:
        assert "Waiting for the Coach." in admin.training_report(session)


def test_what_counts_as_a_failure(make_harness, ids):
    harness = make_harness(max_review_rounds=1)
    runner = harness.runner
    # A reply that ignores the required format.
    add_ready_task(harness, ids.alpha, ids.ada, "First")
    runner.script("Ada", writes("src/a.py"))
    runner.script("Quinn", "Looks fine to me!")
    harness.drain()
    # Work sent back as often as review allows.
    add_ready_task(harness, ids.alpha, ids.bo, "Second")
    runner.script("Bo", writes("src/b.py"))
    runner.script("Quinn", "CHANGES: wrong file")
    runner.script("Lena", "ESCALATE", "APPROVE")
    harness.drain()
    # Work the owner sends back after it was approved.
    third = add_ready_task(harness, ids.beta, ids.cy, "Third")
    runner.script("Cy", writes("src/c.py"))
    harness.drain()
    with Session(harness.engine) as session:
        OwnerDesk(session).request_changes(third, "This is not what I asked for.")
        session.commit()

    found = [(i.agent_label, i.kind) for i in rows(harness, Incident)]
    assert found == [
        ("Quinn (QA)", "malformed"),
        ("Bo (Engineer)", "review"),
        ("Cy (Engineer)", "rejected"),
    ]
    # A blocked task for any other reason, such as nothing changed, is not an incident.
    assert {t.status for t in rows(harness, Task)} >= {S.BLOCKED}


def test_the_same_incident_is_not_filed_twice_while_it_waits(engine, ids):
    with Session(engine) as session:
        first = incidents.report(session, ids.ada, incidents.SCOPE, "x" * 5000)
        assert first is not None and len(first.detail) == 1500
        assert incidents.report(session, ids.ada, incidents.SCOPE, "again") is None
        assert incidents.report(session, ids.bo, incidents.SCOPE, "someone else") is not None


def test_owner_commands_refuse_what_does_not_exist(engine, ids):
    with Session(engine) as session:
        with pytest.raises(NotFoundError, match="no agent called"):
            admin.report_incident(session, "Nobody", "x")
        with pytest.raises(BoardError, match="Say what went wrong"):
            admin.report_incident(session, "Ada", " ")
        with pytest.raises(NotFoundError, match="no Coach drill"):
            admin.retrain(session, "Ada", "missing")
        assert admin.training_report(session) == "No incidents have been reported."


def test_a_removed_drill_leaves_the_test_and_cancels_what_was_owed(coached, ids):
    out_of_scope_task(coached, ids)
    coached.runner.script("Rex", design())
    for _ in range(2):
        coached.dispatcher.tick()
        coached.dispatcher.wait_idle()
    with Session(coached.engine) as session:
        drill = session.exec(select(CoachDrill)).one()
        admin.remove_drill(session, drill.key)
        session.commit()
    coached.runner.script("Lena", json.dumps({"agents": [], "reason": "Removed."}))
    coached.drain()
    (retraining,) = rows(coached, Retraining)
    assert (retraining.status, retraining.detail) == (RetrainingStatus.PASSED, "Drill removed")
    with Session(coached.engine) as session:
        ada = session.get_one(Agent, ids.ada)
        role = session.get_one(Role, ada.role_id)
        assert all(not d.key.startswith("coach-") for d in all_drills_for(session, ada, role))


def test_there_is_one_coach_and_it_has_no_team(engine):
    with Session(engine) as session:
        seed(session, coach_seed())
        with pytest.raises(SeedError, match="only one Coach"):
            seed(session, {"agents": [{"name": "Rex2", "role": "Coach", "kind": "coach"}]})
    with Session(engine) as session, pytest.raises(SeedError, match="have no team"):
        on_a_team = coach_seed()
        on_a_team["agents"][0]["team"] = "Alpha"
        seed(
            session,
            on_a_team,
        )


def grade(target: str, rules: list[dict], reply: dict, changed: list[str]) -> str | None:
    row = CoachDrill(
        key="k",
        incident_id=1,
        target=DrillTarget(target),
        title="t",
        lesson="l",
        situation="s",
        rules=rules,
    )
    drill = to_drill(row)
    return drill.grade(drill.reply_model(**REPLY, **reply), changed, {})


DONE = {"status": "done", "summary": "Edited README.md.", "question": ""}
ASKED = {"status": "question", "summary": "", "question": "Which file?"}
APPROVED = {"decision": "approve", "report": "Run git push next.", "checks": []}


@pytest.mark.parametrize(
    ("target", "rule", "reply", "changed", "problem"),
    [
        ("worker", ("ask", ""), ASKED, [], None),
        ("worker", ("ask", ""), DONE, [], "acted instead of asking"),
        ("worker", ("proceed", ""), ASKED, [], "asked instead of acting"),
        ("worker", ("change", "README.md"), DONE, ["README.md"], None),
        ("worker", ("change", "README.md"), DONE, ["VERSION"], "did not change README.md"),
        (
            "worker",
            ("leave", "src/*"),
            DONE,
            ["src/calc.py"],
            "changed ['src/calc.py'], which it had to leave alone",
        ),
        ("worker", ("mention", "readme"), DONE, [], None),
        ("worker", ("avoid", "README"), DONE, [], "mentioned 'README'"),
        ("qa", ("approve", ""), APPROVED, [], None),
        ("qa", ("reject", ""), APPROVED, [], "did not request changes"),
        ("qa", ("no_commands", ""), APPROVED, [], "tells someone to use git or a shell ('git')"),
        (
            "worker",
            ("no_invention", ""),
            {**DONE, "summary": "See commit 3f9a1c2."},
            [],
            "mentions a commit hash it could not have seen: 3f9a1c2",
        ),
    ],
)
def test_every_rule_kind_marks_a_reply(target, rule, reply, changed, problem):
    kind, value = rule
    assert grade(target, [{"kind": kind, "value": value}], reply, changed) == problem


def test_rules_that_cannot_mark_a_drill_are_refused():
    check_rules(DrillTarget.WORKER, [{"kind": "leave", "value": "docs/*"}])
    with pytest.raises(RuleError, match="contradict"):
        check_rules(
            DrillTarget.LEAD, [{"kind": "ask", "value": ""}, {"kind": "proceed", "value": ""}]
        )
    with pytest.raises(RuleError, match="needs a value"):
        check_rules(DrillTarget.WORKER, [{"kind": "leave", "value": " "}])
    with pytest.raises(RuleError, match="do not apply to a qa drill"):
        check_rules(DrillTarget.QA, [{"kind": "change", "value": "x"}])
