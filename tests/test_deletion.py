"""Deleting for good: former agents and retired teams, and team sizes up to a hall."""

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import fresh_seed
from workforce import deletion, staffing
from workforce.api.app import PASSWORD_HEADER, create_app
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import init_db
from workforce.memory import MemoryStore
from workforce.models import (
    Agent,
    CoachDrill,
    DrillTarget,
    EngagementRule,
    Incident,
    Question,
    Retraining,
    Task,
    TaskEvent,
    TaskStatus,
    Team,
    Transcript,
)
from workforce.seed import seed

KEY = {PASSWORD_HEADER: "open sesame"}


def done_task(session: Session, team: int, who: int, title: str) -> int:
    board = Board(session)
    task = board.create_task(team_id=team, title=title, created_by="owner")
    board.assign(task.id, who, actor="owner")
    board.transition(task.id, TaskStatus.READY, actor="owner")
    return task.id


def a_drill_from(session: Session, agent: int, learner: int) -> int:
    incident = Incident(agent_id=agent, agent_label="x", kind="review", detail="Missed a test")
    session.add(incident)
    session.flush()
    drill = CoachDrill(key=f"coach-{incident.id}", incident_id=incident.id,
                       target=DrillTarget.WORKER, title="Test it", lesson="Write the test",
                       situation="s")  # fmt: skip
    session.add(drill)
    session.flush()
    session.add(Retraining(drill_id=drill.id, agent_id=learner))
    return drill.id


def test_a_former_agent_is_deleted_with_their_history_but_not_the_teams_work(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    memory = MemoryStore(tmp_path / "memory")
    memory.remember_for_agent("Ada", ["Prefers small commits"], source="task:1")
    api = TestClient(create_app(engine, password="open sesame", overlay=saved, memory=memory))
    with Session(engine) as session:
        task = done_task(session, ids.alpha, ids.ada, "Ada's work")
        session.add(Transcript(agent_id=ids.ada, agent_label="Ada", about="task:1", prompt="",
                               reply="", ok=True, cost_usd=0.5))  # fmt: skip
        drill = a_drill_from(session, ids.ada, ids.bo)
        ChainOfCommand(session).ask(session.get_one(Agent, ids.ada), "Which file?", task_id=task)
        session.add(EngagementRule(source=f"agent:{ids.ada}", target=f"agent:{ids.lena}"))
        session.commit()

    on_team = api.post(f"/office/admin/agents/{ids.ada}/delete", headers=KEY)
    assert on_team.status_code == 409 and "still on a team" in on_team.json()["detail"]
    with Session(engine) as session:  # what the task had asked is settled before removal
        Board(session).transition(task, TaskStatus.CANCELLED, actor="owner")
        session.commit()
    assert api.post(f"/office/admin/agents/{ids.ada}/remove", headers=KEY).status_code == 200
    assert [a["name"] for a in api.get("/office/admin/options").json()["former"]] == ["Ada"]

    gone = api.post(f"/office/admin/agents/{ids.ada}/delete", headers=KEY)
    assert gone.json() == {"name": "Ada"}
    with Session(engine) as session:
        assert session.get(Agent, ids.ada) is None
        assert session.get_one(Task, task).assignee_id is None, "the team's work stays"
        assert session.exec(select(Transcript)).all() == []
        assert session.exec(select(Question)).all() == []
        assert session.exec(select(EngagementRule)).all() == []
        kept = session.get_one(CoachDrill, drill)
        assert kept.incident_id is None, "the drill stays; it no longer points at the mistake"
        assert session.exec(select(Retraining)).one().agent_id == ids.bo
    assert memory.agent_notes("Ada") == "" and not (tmp_path / "memory" / "agents" / "ada").exists()
    assert api.get("/office/admin/options").json()["former"] == []

    # A re-seed would bring Ada back from the seed file; the office file deletes her again.
    with Session(engine) as session:
        seed(session, fresh_seed())
        changes = staffing.Overlay(saved)
        staffing.apply_overlay(session, changes)
        deletion.apply_deletions(session, changes)
        session.commit()
        assert session.exec(select(Agent).where(Agent.name == "Ada")).first() is None


def test_a_retired_team_is_deleted_with_its_members_tasks_and_questions(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    with Session(engine) as session:
        task = done_task(session, ids.beta, ids.cy, "Beta's work")
        chain = ChainOfCommand(session)
        asked = chain.ask(session.get_one(Agent, ids.cy), "Which paper?", task_id=task)
        chain.escalate(asked)  # Beta has no Lead: Cap passes it on to the owner
        Board(session).log(session.get_one(Task, task), "Cy", "note", "x")
        alpha_task = done_task(session, ids.alpha, ids.ada, "Alpha's work")
        a_drill_from(session, ids.cy, ids.ada)
        session.add(EngagementRule(source=f"team:{ids.beta}", target="kind:captain"))
        session.commit()

    live = api.post(f"/office/admin/teams/{ids.beta}/delete", headers=KEY)
    assert live.status_code == 409 and "Retire it first" in live.json()["detail"]
    assert api.post(f"/office/admin/teams/{ids.beta}/retire", headers=KEY).status_code == 200
    gone = api.post(f"/office/admin/teams/{ids.beta}/delete", headers=KEY).json()
    assert gone == {"team": "Beta", "agents": 1}

    with Session(engine) as session:
        assert session.get(Team, ids.beta) is None and session.get(Agent, ids.cy) is None
        assert [t.id for t in session.exec(select(Task))] == [alpha_task]
        assert {e.task_id for e in session.exec(select(TaskEvent))} == {alpha_task}
        assert session.exec(select(Question)).all() == []
        assert session.exec(select(EngagementRule)).all() == []
        assert session.exec(select(CoachDrill)).one().incident_id is None
        assert session.get(Agent, ids.cap) is not None
    assert "Beta" not in [t["name"] for t in api.get("/office/admin/options").json()["teams"]]
    text_saved = saved.read_text()
    assert "[[deleted_teams]]" in text_saved and 'name = "Beta"' in text_saved

    with Session(engine) as session:
        seed(session, fresh_seed())
        changes = staffing.Overlay(saved)
        staffing.apply_overlay(session, changes)
        deletion.apply_deletions(session, changes)
        session.commit()
        assert session.exec(select(Team).where(Team.name == "Beta")).first() is None


def test_a_team_may_grow_to_forty_and_the_size_is_kept(engine, ids, tmp_path):
    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    grown = api.post(f"/office/admin/teams/{ids.alpha}/size", json={"size": 12}, headers=KEY)
    assert grown.json() == {"team": "Alpha", "size": 12}
    assert api.post(f"/office/admin/teams/{ids.alpha}/size", json={"size": 41},
                    headers=KEY).status_code == 409  # fmt: skip
    small = api.post(f"/office/admin/teams/{ids.alpha}/size", json={"size": 2}, headers=KEY)
    assert small.status_code == 409 and "already has 4 agents" in small.json()["detail"]
    with Session(engine) as session:
        seed(session, fresh_seed())  # the seed file says 5...
        staffing.apply_overlay(session, staffing.Overlay(saved))  # ...the office said 12
        session.commit()
        assert session.get_one(Team, ids.alpha).max_agents == 12


def test_an_older_database_keeps_its_drills_when_their_link_becomes_optional(engine, ids):
    with Session(engine) as session:
        a_drill_from(session, ids.ada, ids.bo)
        session.commit()
    with engine.connect() as connection:  # coachdrill as it was in version 30
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
        for statement in (
            "CREATE TABLE keep AS SELECT * FROM coachdrill",
            "DROP TABLE coachdrill",
            'CREATE TABLE coachdrill (id INTEGER NOT NULL, "key" VARCHAR NOT NULL, '
            "incident_id INTEGER NOT NULL, target VARCHAR(7) NOT NULL, title VARCHAR NOT NULL, "
            "lesson VARCHAR NOT NULL, situation VARCHAR NOT NULL, files JSON, rules JSON, "
            "active BOOLEAN NOT NULL, created_at DATETIME NOT NULL, roles JSON, PRIMARY KEY (id), "
            "FOREIGN KEY(incident_id) REFERENCES incident (id))",
            'INSERT INTO coachdrill (id, "key", incident_id, target, title, lesson, situation, '
            'files, rules, active, created_at, roles) SELECT id, "key", incident_id, target, '
            "title, lesson, situation, files, rules, active, created_at, roles FROM keep",
            "DROP TABLE keep",
            *(
                f"ALTER TABLE person DROP COLUMN {column}"
                for column in (
                    "workspace",
                    "credential",
                    "monthly_cap_usd",
                    "daily_cap_usd",
                    "discord_channel",
                )
            ),
            "ALTER TABLE chatmessage DROP COLUMN person_id",
            "DROP INDEX ix_transcript_charged_to",
            "ALTER TABLE transcript DROP COLUMN charged_to",
            "ALTER TABLE team DROP COLUMN flow",
            "ALTER TABLE team DROP COLUMN intake",
            "ALTER TABLE team DROP COLUMN asking",
            "ALTER TABLE team DROP COLUMN handoffs",
            "ALTER TABLE brief DROP COLUMN notes",
            "ALTER TABLE brief DROP COLUMN feedback",
            "ALTER TABLE brief DROP COLUMN plan_round",
            "ALTER TABLE task DROP COLUMN step_of",
            "ALTER TABLE task DROP COLUMN step",
            "ALTER TABLE task DROP COLUMN steps_done",
            "ALTER TABLE task DROP COLUMN step_target",
            "ALTER TABLE task DROP COLUMN path",
            "ALTER TABLE task DROP COLUMN steps_running",
            "ALTER TABLE notification DROP COLUMN person_id",
            "PRAGMA user_version = 30",
        ):
            connection.exec_driver_sql(statement)
        connection.commit()
        connection.exec_driver_sql("PRAGMA foreign_keys = ON")
    init_db(engine)
    with Session(engine) as session:
        drill = session.exec(select(CoachDrill)).one()
        assert (drill.title, drill.incident_id is not None) == ("Test it", True)
        assert session.exec(select(Retraining)).one().drill_id == drill.id
        drill.incident_id = None  # now allowed
        session.add(drill)
        session.commit()


def test_a_role_is_deleted_for_good_with_its_agents_and_lessons(engine, ids, tmp_path):
    from fastapi.testclient import TestClient

    from tests.conftest import _role
    from workforce.api.app import PASSWORD_HEADER, create_app
    from workforce.models import Lesson, Role
    from workforce.seed import seed

    saved = tmp_path / "office.toml"
    with Session(engine) as session:
        alpha = session.get_one(Team, ids.alpha)
        alpha.max_agents = 8
        session.add(alpha)
        session.commit()
        tess = {"name": "Tess", "role": "Tester", "team": "Alpha"}
        seed(session, {"roles": [_role("Tester")], "agents": [tess]})
        tester = session.exec(select(Role).where(Role.name == "Tester")).one()
        session.add(Lesson(role_id=tester.id, text="Test the edges."))
        session.commit()
        tester_id = tester.id
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    key = {PASSWORD_HEADER: "open sesame"}
    roles = {r["name"]: r for r in api.get("/office/admin/options").json()["roles"]}
    assert roles["Tester"]["agents"] == 1 and roles["Tester"]["undeletable"] == ""
    assert "lead" in roles["Lead"]["undeletable"] and "Cap" in roles["Captain"]["undeletable"]
    refused = api.post(f"/office/admin/roles/{roles['Lead']['id']}/delete", headers=key)
    assert refused.status_code == 409

    gone = api.post(f"/office/admin/roles/{tester_id}/delete", headers=key).json()
    assert gone == {"role": "Tester", "agents": ["Tess"]}
    with Session(engine) as session:
        assert session.get(Role, tester_id) is None
        assert session.exec(select(Agent).where(Agent.name == "Tess")).first() is None
        assert not session.exec(select(Lesson)).all()
        # A re-seed that brings the role back deletes it again.
        tess = {"name": "Tess", "role": "Tester", "team": "Alpha"}
        seed(session, {"roles": [_role("Tester")], "agents": [tess]})
        deletion.apply_deletions(session, staffing.Overlay(saved))
        session.commit()
        assert session.exec(select(Role).where(Role.name == "Tester")).first() is None
