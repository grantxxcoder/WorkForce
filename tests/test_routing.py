"""Who gets a task is decided by code, from the files it changes."""

import json

import pytest
from sqlmodel import Session, select

from workforce.models import Agent, AgentKind, Project, Role, Task, TaskStatus
from workforce.owner import OwnerDesk
from workforce.routing import RoutingError, route


@pytest.fixture
def docs_writer(engine, ids) -> int:
    """A Documenter joins Alpha: docs and the README only."""
    with Session(engine) as session:
        role = Role(
            name="Documenter",
            purpose="Be the Documenter.",
            instructions="i",
            model="m",
            allowed_tools=["Read", "Edit", "Write"],
            write_scope=["docs/*", "README.md"],
        )
        session.add(role)
        session.flush()
        writer = Agent(name="Dex", kind=AgentKind.WORKER, role_id=role.id, team_id=ids.alpha)
        session.add(writer)
        session.commit()
        return writer.id


def people(session, parts):
    return [(session.get_one(Agent, part.agent.id).name, list(part.files)) for part in parts]


def test_a_task_goes_to_someone_allowed_to_change_every_file(engine, ids, docs_writer):
    with Session(engine) as session:
        ada = session.get_one(Agent, ids.ada)
        dex = session.get_one(Agent, docs_writer)
        # Engineers may change src/* and README.md; the Documenter docs/* and README.md.
        assert people(session, route(session, ids.alpha, ["docs/guide.md"], ada)) == [
            ("Dex", ["docs/guide.md"])
        ]  # the Lead's choice could not do it, so it is not theirs
        assert people(session, route(session, ids.alpha, ["README.md"], dex)) == [
            ("Dex", ["README.md"])
        ]  # either could: the Lead's choice stands
        assert people(session, route(session, ids.alpha, ["./src/a.py", "src/a.py"])) == [
            ("Ada", ["src/a.py"])
        ]  # nobody preferred: the least busy who may, and a file named twice counts once


def test_work_no_one_person_may_do_is_split_by_who_may_change_what(engine, ids, docs_writer):
    with Session(engine) as session:
        parts = route(session, ids.alpha, ["src/server.py", "docs/api.md", "src/render.py"])
        assert people(session, parts) == [
            ("Ada", ["src/server.py", "src/render.py"]),
            ("Dex", ["docs/api.md"]),
        ]


def test_files_outside_everyones_limits_are_refused_with_the_reason(engine, ids, docs_writer):
    with Session(engine) as session:
        project = session.get_one(Project, ids.project)
        project.protected = ["package.json"]
        session.add(project)
        session.flush()
        with pytest.raises(RoutingError) as refused:
            route(session, ids.alpha, ["src/a.py", "CONTRIBUTING.md", ".env"])
        said = str(refused.value)
        assert "Nobody on the team may change CONTRIBUTING.md, .env" in said
        assert "Documenter may change docs/*, README.md" in said
        with pytest.raises(RoutingError, match="package"):  # protected from everyone here
            route(session, ids.alpha, ["package.json"])


def test_the_busier_of_two_who_could_is_passed_over(engine, ids):
    with Session(engine) as session:
        session.add(
            Task(
                project_id=ids.project,
                team_id=ids.alpha,
                title="t",
                created_by="o",
                assignee_id=ids.ada,
                status=TaskStatus.READY,
            )
        )
        session.flush()
        assert people(session, route(session, ids.alpha, ["src/a.py"])) == [("Bo", ["src/a.py"])]


def plan(*tasks):
    return json.dumps(
        {
            "tasks": [
                {"title": t, "description": f"Do: {t}", "assignee": who, "files": files}
                for t, who, files in tasks
            ]
        }
    )


def brief(harness, ids, text="Update the docs and the server"):
    with Session(harness.engine) as session:
        OwnerDesk(session).brief_team(ids.alpha, text)
        session.commit()
    harness.dispatcher.tick()
    harness.dispatcher.wait_idle()


def test_a_leads_plan_is_routed_and_split_by_code(harness, ids, docs_writer):
    harness.runner.script(
        "Lena",
        plan(
            ("Comments", "Documenter", ["src/server.py", "docs/api.md"]),  # the wrong person
            ("Readme", "", ["README.md"]),  # nobody named: code decides
        ),
    )
    brief(harness, ids)

    with Session(harness.engine) as session:
        tasks = session.exec(select(Task).order_by(Task.id)).all()
        got = [(t.title, session.get_one(Agent, t.assignee_id).name, t.files) for t in tasks]
        assert got[0] == ("Comments (1 of 2)", "Ada", ["src/server.py"])
        assert got[1] == ("Comments (2 of 2)", "Dex", ["docs/api.md"])
        assert got[2][0] == "Readme" and got[2][2] == ["README.md"]
        assert "Your part: change only src/server.py" in tasks[0].description
        assert all(t.status is TaskStatus.READY for t in tasks)
    roster = harness.runner.requests_for("Lena")[0].prompt
    assert "- Documenter: Be the Documenter. May change: docs/*, README.md." in roster
    assert "plan by what must change, not by who" in roster


def test_a_refused_plan_goes_back_to_the_lead_once_before_the_owner_hears(
    harness, ids, docs_writer
):
    harness.runner.script(
        "Lena",
        plan(("Contributing", "Documenter", ["CONTRIBUTING.md"])),
        plan(("Contributing", "", ["docs/contributing.md"])),
    )
    brief(harness, ids, "Write a contributing guide")

    again = harness.runner.requests_for("Lena")[1].prompt
    assert (
        "Your last plan could not be used: Nobody on the team may change CONTRIBUTING.md" in again
    )
    with Session(harness.engine) as session:
        task = session.exec(select(Task)).one()  # nothing from the refused plan was kept
        assert (task.files, session.get_one(Agent, task.assignee_id).name) == (
            ["docs/contributing.md"],
            "Dex",
        )
        assert OwnerDesk(session).inbox().failed_briefs == []
