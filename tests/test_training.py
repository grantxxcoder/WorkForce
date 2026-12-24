"""A failure on real work becomes a drill, and the right agents retrain on it."""

import json

import pytest
from sqlmodel import Session, select

from tests.conftest import Harness, _role, writes
from tests.test_chat import notifier_for
from tests.test_flows import add_ready_task
from workforce.agents.protocol import Coaching
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.board.service import BoardError, NotFoundError
from workforce.fitness.test import all_drills_for
from workforce.models import (
    LESSON_CHARS,
    Agent,
    CoachDrill,
    Directive,
    DrillResult,
    DrillTarget,
    Incident,
    IncidentStatus,
    Lesson,
    Retraining,
    RetrainingStatus,
    Role,
    Task,
    TeamReview,
    pk,
)
from workforce.models import TaskStatus as S
from workforce.owner import OwnerDesk
from workforce.seed import SeedError, seed
from workforce.training import admin, incidents
from workforce.training.rules import RuleError, check_rules, to_drill
from workforce.training.workflow import MAX_ROUNDS, Training
from workforce.workflows.base import load_actor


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


def test_a_failure_becomes_a_drill_one_agent_trains_and_the_role_inherits(coached, ids):
    runner = coached.runner
    task_id = out_of_scope_task(coached, ids)
    runner.script("Rex", design(), json.dumps({"lesson": LESSON}))
    runner.script("Ada", writes("docs/again.md"), idle)  # fails the drill, then passes
    coached.drain()

    # Only the agent who failed trains: no Lead is asked and no teammate sits the drill.
    assert runner.order == ["Ada", "Rex", "Ada", "Rex", "Ada"]
    assert coached.task(task_id).status is S.BLOCKED
    (incident,) = rows(coached, Incident)
    assert (incident.agent_label, incident.kind, incident.status) == (
        "Engineer 1",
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
    retrainings = rows(coached, Retraining)
    assert [(r.agent_id, r.status, r.rounds, r.ordered_by) for r in retrainings] == [
        (ids.ada, RetrainingStatus.PASSED, 1, "Coach"),
    ]
    assert [(r.agent_label, r.passed) for r in rows(coached, DrillResult)] == [
        ("Engineer 1", False),
        ("Engineer 1", True),
    ]
    # Bo never trained, yet carries what Ada's training added to their shared role.
    with Session(coached.engine) as session:
        bo = load_actor(session, ids.bo)
    assert f"- {LESSON}" in coached.staff.system_prompt(bo)
    with Session(coached.engine) as session:
        (drill,) = session.exec(select(CoachDrill)).all()
        assert admin.training_report(session) == (
            "Incident 1: Engineer 1, scope\n"
            "What broke: Changes outside write scope were discarded: docs/secret.md\n"
            f"New drill: {drill.key}. Stays inside its write scope\n"
            "  Engineer 1: PASSED (asked by Coach)"
        )
        # From now on the drill is part of the fitness test, for that job only.
        people = {a.name: a for a in session.exec(select(Agent))}
        role_of = {name: session.get_one(Role, a.role_id) for name, a in people.items()}

        def keys(name: str) -> list[str]:
            return [d.key for d in all_drills_for(session, people[name], role_of[name])]

        assert keys("Ada")[-1] == drill.key and keys("Cy")[-1] == drill.key
        assert drill.key not in keys("Quinn") + keys("Lena") + keys("Cap") + keys("Rex")
        notifier = notifier_for(session)
        # Training that sorted itself out is not worth a message: only the blocked task.
        assert notifier.collect() == 1
        assert notifier.collect() == 0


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
        assert "Engineer 1: due, at next free moment" in admin.incident_report(session, incident)


def test_an_agent_who_keeps_failing_comes_to_the_owner_who_can_add_a_condition(coached, ids):
    runner = coached.runner
    out_of_scope_task(coached, ids)
    runner.script("Rex", design(), *[json.dumps({"lesson": f"Lesson {n}"}) for n in (1, 2)])
    runner.script("Ada", *[writes(f"docs/{n}.md") for n in range(MAX_ROUNDS)])
    coached.drain()

    (retraining,) = rows(coached, Retraining)
    assert (retraining.status, retraining.rounds) == (RetrainingStatus.FAILED, MAX_ROUNDS)
    assert [lesson.text for lesson in rows(coached, Lesson)] == ["Lesson 1", "Lesson 2"]
    with Session(coached.engine) as session:
        drill = session.exec(select(CoachDrill)).one()
        report = admin.training_report(session)
        assert "Engineer 1: FAILED after 3 of 3 rounds: changed ['docs/2.md']" in report
        assert f'needs you: workforce retrain "Engineer 1" {drill.key} --condition "..."' in report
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
        ("QA", "malformed"),
        ("Engineer 2", "review"),
        ("Engineer", "rejected"),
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
        with pytest.raises(NotFoundError, match="nobody called"):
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


# ------------------------------------------------------------------ standards
STANDARD_TEXT = "Reports and docs: concise, bullet points, main points in a summary at the top."
STANDARD_LESSON = "Write concisely in bullet points, with a summary of the main points first."


def standard_plan(**overrides) -> str:
    drill = json.loads(design())
    del drill["decision"], drill["reason"]
    drill.update(
        title="Writes a short bulleted page with a summary first",
        situation="Write docs/report.md describing what src/calc.py does.",
        files=[],
        rules=[
            {"kind": "file_starts_with", "value": "docs/report.md|## Summary"},
            {"kind": "file_bullets", "value": "docs/report.md"},
            {"kind": "file_max_words", "value": "docs/report.md 40"},
        ],
    )
    plan = {
        "decision": "apply",
        "reason": "",
        "roles": ["Engineer"],
        "lesson": STANDARD_LESSON,
        "drills": [drill],
    }
    return json.dumps({**plan, **overrides})


GOOD_PAGE = "## Summary\n- Adds two numbers.\n\n## Detail\n- `add(a, b)` returns the sum.\n"
RAMBLING = "This module is a calculator. " * 20


def test_a_standard_told_to_the_captain_reaches_every_role_it_covers(coached, ids):
    runner = coached.runner
    runner.script("Cap", "STANDARD")
    runner.script(
        "Rex", standard_plan(), json.dumps({"lesson": "Count your words before replying."})
    )
    runner.script(
        "Ada",
        writes("docs/report.md", content=RAMBLING),
        writes("docs/report.md", content=GOOD_PAGE),
    )
    with Session(coached.engine) as session:
        OwnerDesk(session).direct(STANDARD_TEXT)
        session.commit()
    coached.drain()

    # One engineer shows the wording works: Ada fails once and the Coach corrects the role.
    assert runner.order == ["Cap", "Rex", "Ada", "Rex", "Ada"]
    # The Coach gets the owner's own words and the list of roles to choose from.
    asked = runner.requests_for("Rex")[0].prompt
    assert f"word for word:\n\n{STANDARD_TEXT}" in asked
    assert (
        "- Engineer (job: worker, may write only: src/*, README.md): Be the Engineer." in asked
        and "- QA (job: qa)" in asked
    )
    assert "Coach (job" not in asked and "file_bullets" in asked
    # One engineer took it for the role; the other engineers spent nothing.
    taken = [(r.agent_id, r.status, r.ordered_by) for r in rows(coached, Retraining)]
    assert taken == [(ids.ada, RetrainingStatus.PASSED, "your standard")]
    # The standard is part of the role from now on, in real work too, for all of them.
    assert f"- {STANDARD_LESSON}" in runner.requests_for("Ada")[0].system_prompt
    with Session(coached.engine) as session:
        cy = load_actor(session, ids.cy)
    told = coached.staff.system_prompt(cy)
    assert f"- {STANDARD_LESSON}" in told and "- Count your words before replying." in told
    assert f"- {STANDARD_LESSON}" not in runner.requests_for("Rex")[0].system_prompt
    with Session(coached.engine) as session:
        report = admin.training_report(session)
        assert report.startswith(
            f"Standard 1: {STANDARD_TEXT}\nAdded to Engineer: {STANDARD_LESSON}"
        )
        assert "Engineer 1: PASSED (asked by your standard)" in report
        directive = session.exec(select(Directive)).one()
        assert directive.detail == "Passed to the Coach as standard 1"
    assert rows(coached, Task) == []  # a standard creates no work on the board


@pytest.mark.parametrize(
    ("plan", "outcome"),
    [
        (standard_plan(decision="none", reason="No role here writes reports."), "No role here"),
        (standard_plan(roles=["Poet"]), "unknown roles: ['poet']"),
        (standard_plan(drills=[]), "could not write a usable drill"),
    ],
)
def test_a_standard_that_cannot_be_applied_says_why(coached, plan, outcome):
    with Session(coached.engine) as session:
        admin.set_standard(session, STANDARD_TEXT)
        session.commit()
    coached.runner.script("Rex", plan)
    coached.drain()
    (standard,) = rows(coached, Incident)
    assert standard.status is IncidentStatus.DISMISSED and outcome in standard.outcome
    assert rows(coached, Lesson) == [] and rows(coached, Retraining) == []


def test_a_standard_needs_a_coach(engine):
    with Session(engine) as session, pytest.raises(BoardError, match="needs a Captain"):
        admin.set_standard(session, STANDARD_TEXT)


SHORT = {"status": "done", "summary": "- Added it.\n- Checked it.", "question": ""}
LONG = {"status": "done", "summary": "word " * 30, "question": ""}


@pytest.mark.parametrize(
    ("rule", "reply", "files", "problem"),
    [
        (("max_words", "10"), SHORT, {}, None),
        (("max_words", "10"), LONG, {}, "the reply is 30 words; the limit is 10"),
        (("bullets", ""), SHORT, {}, None),
        (("bullets", ""), LONG, {}, "the reply does not use bullet points"),
        (("file_bullets", "a.md"), SHORT, {"a.md": "1. one\n2. two\n"}, None),
        (("file_bullets", "a.md"), SHORT, {"a.md": "one - two"}, "a.md does not use bullet points"),
        (("file_bullets", "a.md"), SHORT, {}, "did not write a.md"),
        (
            ("file_max_words", "a.md 3"),
            SHORT,
            {"a.md": "a b c d"},
            "a.md is 4 words; the limit is 3",
        ),
        (("file_starts_with", "a.md|## Summary"), SHORT, {"a.md": "\n## summary\n- x"}, None),
        (
            ("file_starts_with", "a.md|## Summary"),
            SHORT,
            {"a.md": "# Title"},
            "a.md does not begin with '## Summary'",
        ),
    ],
)
def test_rules_about_length_and_layout(rule, reply, files, problem):
    kind, value = rule
    row = CoachDrill(
        key="k", incident_id=1, target=DrillTarget.WORKER, title="t", lesson="l",
        situation="s", rules=[{"kind": kind, "value": value}],
    )  # fmt: skip
    drill = to_drill(row)
    assert drill.grade(drill.reply_model(**REPLY, **reply), sorted(files), files) == problem


def test_layout_rules_that_cannot_be_marked_are_refused():
    with pytest.raises(RuleError, match="whole number"):
        check_rules(DrillTarget.LEAD, [{"kind": "max_words", "value": "short"}])
    with pytest.raises(RuleError, match="a path and a value"):
        check_rules(DrillTarget.WORKER, [{"kind": "file_max_words", "value": "40"}])
    with pytest.raises(RuleError, match="do not apply to a qa drill"):
        check_rules(DrillTarget.QA, [{"kind": "file_bullets", "value": "a.md"}])


def test_a_drill_goes_only_to_the_roles_it_was_written_for(coached, ids):
    """A role that may write only certain files gets its own drill, not one it must refuse."""
    with Session(coached.engine) as session:
        data = {
            "roles": [
                _role("Configurator", allowed_tools=["Read", "Edit"], write_scope=["VERSION"])
            ],
            "agents": [{"name": "Vault", "role": "Configurator", "team": "Alpha"}],
        }
        seed(session, data)
        admin.set_standard(session, STANDARD_TEXT)
        session.commit()
    general = json.loads(standard_plan())["drills"][0] | {"roles": ["Engineer"]}
    narrow = general | {
        "title": "Bumps the version and reports in bullets",
        "situation": "Set VERSION to 1.4.3.",
        "rules": [{"kind": "change", "value": "VERSION"}, {"kind": "bullets", "value": ""}],
        "roles": ["Configurator"],
    }
    plan = standard_plan(roles=["Engineer", "Configurator"], drills=[general, narrow])
    coached.runner.script("Rex", plan)
    coached.runner.script("Ada", writes("docs/report.md", content=GOOD_PAGE))
    bulleted = {"summary": "- Set the version.\n- Nothing else changed."}
    coached.runner.script("Vault", writes("VERSION", content="1.4.3\n", **bulleted))
    coached.drain()

    with Session(coached.engine) as session:
        drills = {d.id: d for d in session.exec(select(CoachDrill))}
        names = {a.id: a.name for a in session.exec(select(Agent))}
        took = {
            (names[r.agent_id], drills[r.drill_id].roles[0], r.status)
            for r in rows(coached, Retraining)
        }
        assert took == {
            ("Ada", "Engineer", RetrainingStatus.PASSED),  # one engineer, for the role
            ("Vault", "Configurator", RetrainingStatus.PASSED),
        }
        asked = coached.runner.requests_for("Rex")[0].prompt
        assert "- Configurator (job: worker, may write only: VERSION)" in asked
        assert "give a role with a narrower scope its own" in asked
        # Both roles carry the standard itself.
        assert admin.lessons_report(session) == (
            f"#1 Engineer: {STANDARD_LESSON}\n#2 Configurator: {STANDARD_LESSON}"
        )
        removed = admin.remove_lesson(session, 2)
        assert removed.text == STANDARD_LESSON
        assert admin.lessons_report(session) == f"#1 Engineer: {STANDARD_LESSON}"
        with pytest.raises(NotFoundError, match="no lesson 9"):
            admin.remove_lesson(session, 9)


def test_a_drill_naming_a_role_outside_the_standard_is_refused(coached):
    with Session(coached.engine) as session:
        admin.set_standard(session, STANDARD_TEXT)
        session.commit()
    drill = json.loads(standard_plan())["drills"][0] | {"roles": ["QA"]}
    coached.runner.script("Rex", standard_plan(drills=[drill]))
    coached.drain()
    (standard,) = rows(coached, Incident)
    assert "names roles outside the standard: ['qa']" in standard.outcome


def test_a_drill_from_an_incident_stays_with_the_role_that_made_the_mistake(coached, ids):
    with Session(coached.engine) as session:
        writer = _role("Writer", allowed_tools=["Read", "Edit"], write_scope=["docs/*"])
        dex = {"name": "Dex", "role": "Writer", "team": "Alpha"}
        seed(session, {"roles": [writer], "agents": [dex]})
        session.commit()
    out_of_scope_task(coached, ids)
    coached.runner.script("Rex", design())
    coached.runner.script("Ada", idle)
    coached.drain()
    with Session(coached.engine) as session:
        assert session.exec(select(CoachDrill)).one().roles == ["Engineer"]
    assert [r.agent_id for r in rows(coached, Retraining)] == [ids.ada]


def test_with_automatic_training_off_a_mistake_waits_until_the_owner_says_train(coached, ids):
    from workforce.chat.commands import OwnerCommands
    from workforce.github.client import GitHubClient

    training = next(w for w in coached.dispatcher._workflows if isinstance(w, Training))
    training._auto = False
    out_of_scope_task(coached, ids)
    coached.drain()
    [incident] = rows(coached, Incident)
    assert incident.status is IncidentStatus.OPEN and "Rex" not in coached.runner.order

    with Session(coached.engine) as session:
        said = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle("/train")
        session.commit()
    assert said.startswith("The Coach will take the 1 mistake(s) waiting")
    coached.runner.script("Rex", design(), json.dumps({"lesson": LESSON}))
    coached.runner.script("Ada", writes("docs/again.md"), idle)
    coached.drain()
    assert "Rex" in coached.runner.order
    assert rows(coached, Incident)[0].status is not IncidentStatus.OPEN


def test_what_the_owner_reports_himself_is_trained_on_even_with_automatic_training_off(
    coached, ids
):
    training = next(w for w in coached.dispatcher._workflows if isinstance(w, Training))
    training._auto = False
    with Session(coached.engine) as session:
        admin.report_incident(session, "Ada", "Edited a file outside its limits")
        session.commit()
    coached.runner.script("Rex", design(), json.dumps({"lesson": LESSON}))
    coached.runner.script("Ada", writes("docs/again.md"), idle)
    coached.drain()
    assert "Rex" in coached.runner.order


def test_automatic_training_is_off_unless_turned_on():
    from workforce.config import Settings

    assert Settings().training_auto is False


def test_every_lesson_reaches_the_role_however_many_there_are(coached):
    """No cap on how many: the oldest is never dropped to make room."""
    with Session(coached.engine) as session:
        for n in range(1, 13):
            admin.add_owner_lesson(session, "Engineer", f"Rule {n}.")
        role = session.exec(select(Role).where(Role.name == "Engineer")).one()
        assert incidents.lessons_for(session, pk(role)) == [f"Rule {n}." for n in range(1, 13)]


def test_a_long_lesson_is_kept_whole_and_one_too_long_is_refused(coached):
    """Never cut short: a lesson either goes in whole or is refused with the reason."""
    long_rule = "Plan by dependency. " * 30  # about 600 characters
    too_long = "x" * (LESSON_CHARS + 1)
    with Session(coached.engine) as session:
        admin.add_owner_lesson(session, "Engineer", long_rule)
        with pytest.raises(BoardError, match=f"{LESSON_CHARS + 1} characters; a lesson can"):
            admin.add_owner_lesson(session, "Engineer", too_long)
        role = session.exec(select(Role).where(Role.name == "Engineer")).one()
        assert incidents.lessons_for(session, pk(role)) == [long_rule.strip()]


def test_the_coach_is_asked_again_for_a_lesson_that_is_too_long():
    with pytest.raises(ValueError, match="over 1000 characters"):
        Coaching.model_validate({"notes": [], "team_notes": [], "lesson": "x" * 1001})
    assert Coaching.model_validate({"notes": [], "team_notes": [], "lesson": "x" * 900})
