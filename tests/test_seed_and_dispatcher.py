import threading

import pytest
from sqlmodel import Session, select

from tests.conftest import fresh_seed
from workforce.db import SCHEMA_VERSION, SchemaMismatchError, init_db, make_engine
from workforce.dispatcher import Dispatcher
from workforce.models import Activity, Agent, AgentKind, Notification, Role, Team
from workforce.seed import SeedError, seed
from workforce.workflows.base import Job


def test_seeding_twice_updates_in_place(engine):
    data = fresh_seed()
    data["roles"][0]["purpose"] = "Write better code."
    with Session(engine) as session:
        seed(session, data)
        session.commit()
        assert len(session.exec(select(Agent)).all()) == 6
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        assert engineer.purpose == "Write better code."


def test_agent_kinds_and_teams_are_loaded(engine, ids):
    with Session(engine) as session:
        cap, lena = session.get_one(Agent, ids.cap), session.get_one(Agent, ids.lena)
        assert (cap.kind, cap.team_id) == (AgentKind.CAPTAIN, None)
        assert (lena.kind, lena.team_id) == (AgentKind.LEAD, ids.alpha)
        assert session.get_one(Agent, ids.ada).kind is AgentKind.WORKER


def reseed_with(engine, *agents: dict, match: str) -> None:
    data = fresh_seed()
    data["agents"] = list(agents)
    with Session(engine) as session, pytest.raises(SeedError, match=match):
        seed(session, data)


def test_team_cap_is_enforced(engine):
    extras = [{"name": f"Extra{i}", "role": "Engineer", "team": "Alpha"} for i in range(2)]
    reseed_with(engine, *extras, match="capped at 5")


def test_only_one_lead_per_team(engine):
    reseed_with(
        engine, {"name": "Lou", "role": "Lead", "team": "Alpha", "kind": "lead"}, match="one Lead"
    )


def test_only_one_captain(engine):
    reseed_with(engine, {"name": "Cap2", "role": "Captain", "kind": "captain"}, match="one Captain")


def test_only_the_captain_may_have_no_team(engine):
    reseed_with(engine, {"name": "Drifter", "role": "Engineer"}, match="have no team")
    reseed_with(
        engine,
        {"name": "Cap", "role": "Captain", "kind": "captain", "team": "Alpha"},
        match="have no team",
    )


def test_roles_with_ungoverned_tools_are_rejected(engine):
    data = fresh_seed()
    data["roles"][0]["allowed_tools"] = ["Read", "Bash"]
    with Session(engine) as session, pytest.raises(SeedError, match="Bash"):
        seed(session, data)


def test_database_from_too_old_a_version_is_refused(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    init_db(engine)
    init_db(engine)  # same version: fine
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA user_version = 2")
        connection.commit()
    with pytest.raises(SchemaMismatchError, match="reset-db"):
        init_db(engine)


def test_a_version_3_database_is_upgraded_in_place_keeping_its_data(engine):
    """Rebuild what version 3 looked like, then check the upgrade."""
    with engine.connect() as connection:
        for column in ("paused", "theme", "retired", "key", "person_id"):
            connection.exec_driver_sql(f"ALTER TABLE team DROP COLUMN {column}")
        connection.exec_driver_sql("ALTER TABLE agent DROP COLUMN model")
        connection.exec_driver_sql("ALTER TABLE agent DROP COLUMN person_id")
        for column in (
            "files",
            "attempts",
            "rerouted",
            "last_failure",
            "ci",
            "ci_since",
            "ci_looked_at",
            "asked_up",
        ):
            connection.exec_driver_sql(f"ALTER TABLE task DROP COLUMN {column}")
        for table in ("directive", "brief", "task"):
            connection.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN urgent")
        connection.exec_driver_sql("ALTER TABLE directive DROP COLUMN person_id")
        connection.exec_driver_sql("DROP TABLE person")
        connection.exec_driver_sql("ALTER TABLE role DROP COLUMN config_editor")
        connection.exec_driver_sql("ALTER TABLE coachdrill DROP COLUMN roles")
        connection.exec_driver_sql("ALTER TABLE packagerequest DROP COLUMN ecosystem")
        connection.exec_driver_sql("ALTER TABLE role DROP COLUMN web_domains")
        connection.exec_driver_sql("ALTER TABLE chatmessage DROP COLUMN agent_id")
        connection.exec_driver_sql("ALTER TABLE chatmessage DROP COLUMN person_id")
        connection.exec_driver_sql("DROP INDEX ix_transcript_charged_to")
        connection.exec_driver_sql("ALTER TABLE transcript DROP COLUMN charged_to")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN flow")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN intake")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN asking")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN handoffs")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN notes")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN feedback")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN plan_round")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN step_of")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN step")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN steps_done")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN step_target")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN path")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN steps_running")
        connection.exec_driver_sql("ALTER TABLE notification DROP COLUMN person_id")
        connection.exec_driver_sql("ALTER TABLE notification DROP COLUMN attachment")
        for column in ("checks", "setup_command", "deps", "protected", "owner_only"):
            connection.exec_driver_sql(f"ALTER TABLE project DROP COLUMN {column}")
        for table in ("notification", "chatmessage", "activity"):
            connection.exec_driver_sql(f"DROP TABLE {table}")
        connection.exec_driver_sql("PRAGMA user_version = 3")
        connection.commit()

    init_db(engine)

    with Session(engine) as session:
        teams = session.exec(select(Team).order_by(Team.id)).all()
        assert [(team.name, team.paused, team.theme) for team in teams] == [
            ("Alpha", False, "midnight-neon"),
            ("Beta", False, "midnight-neon"),
        ]
        assert len(session.exec(select(Agent)).all()) == 6
        assert session.exec(select(Notification)).all() == []
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == SCHEMA_VERSION


class FakeWorkflow:
    def __init__(self, *jobs: tuple[str, int | None]) -> None:
        self.release = threading.Event()
        self.started: list[str] = []
        self.finished: set[str] = set()
        self._jobs = jobs

    def pending(self, _session: Session) -> list[Job]:
        return [
            Job(key, agent_id, lambda key=key: self._run(key))
            for key, agent_id in self._jobs
            if key not in self.finished
        ]

    def _run(self, key: str) -> None:
        self.started.append(key)
        self.release.wait(timeout=5)
        self.finished.add(key)


def finish(dispatcher: Dispatcher, workflow: FakeWorkflow) -> None:
    workflow.release.set()
    dispatcher.wait_idle()
    workflow.release.clear()


def test_a_database_that_had_presentations_by_email_loses_only_those(engine, ids):
    """Version 15 had a column and a table for a feature since taken out."""
    with engine.connect() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE project ADD COLUMN deliver JSON NOT NULL DEFAULT '{}'"
        )
        connection.exec_driver_sql(
            "CREATE TABLE delivery (id INTEGER NOT NULL PRIMARY KEY, "
            "brief_id INTEGER NOT NULL REFERENCES brief (id))"
        )
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN retired")  # came later
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN key")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN person_id")
        connection.exec_driver_sql("ALTER TABLE agent DROP COLUMN model")
        connection.exec_driver_sql("ALTER TABLE agent DROP COLUMN person_id")
        for column in (
            "files",
            "attempts",
            "rerouted",
            "last_failure",
            "ci",
            "ci_since",
            "ci_looked_at",
            "asked_up",
        ):
            connection.exec_driver_sql(f"ALTER TABLE task DROP COLUMN {column}")
        connection.exec_driver_sql("ALTER TABLE packagerequest DROP COLUMN ecosystem")
        connection.exec_driver_sql("ALTER TABLE role DROP COLUMN web_domains")
        connection.exec_driver_sql("ALTER TABLE chatmessage DROP COLUMN agent_id")
        connection.exec_driver_sql("ALTER TABLE chatmessage DROP COLUMN person_id")
        connection.exec_driver_sql("DROP INDEX ix_transcript_charged_to")
        connection.exec_driver_sql("ALTER TABLE transcript DROP COLUMN charged_to")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN flow")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN intake")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN asking")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN handoffs")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN notes")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN feedback")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN plan_round")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN step_of")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN step")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN steps_done")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN step_target")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN path")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN steps_running")
        connection.exec_driver_sql("ALTER TABLE notification DROP COLUMN person_id")
        connection.exec_driver_sql("ALTER TABLE notification DROP COLUMN attachment")
        connection.exec_driver_sql("ALTER TABLE project DROP COLUMN owner_only")
        connection.exec_driver_sql("ALTER TABLE directive DROP COLUMN person_id")
        connection.exec_driver_sql("DROP TABLE person")
        connection.exec_driver_sql("PRAGMA user_version = 15")
        connection.commit()

    init_db(engine)

    with engine.connect() as connection:
        columns = [row[1] for row in connection.exec_driver_sql("PRAGMA table_info(project)")]
        tables = [row[0] for row in connection.exec_driver_sql("SELECT name FROM sqlite_master")]
        assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == SCHEMA_VERSION
    assert "deliver" not in columns
    assert "delivery" not in tables
    with Session(engine) as session:
        assert session.get(Team, ids.alpha) is not None  # everything else is still there


def test_dispatcher_respects_the_running_agent_cap(engine):
    workflow = FakeWorkflow(("a", 1), ("b", 2))
    dispatcher = Dispatcher(engine, [workflow], max_running=1, poll_interval=0.01)
    assert dispatcher.tick() == 1
    assert dispatcher.tick() == 0  # at capacity
    finish(dispatcher, workflow)
    assert dispatcher.tick() == 1
    finish(dispatcher, workflow)
    assert workflow.started == ["a", "b"]


def test_dispatcher_gives_each_agent_one_job_at_a_time(engine):
    workflow = FakeWorkflow(("a", 1), ("b", 1), ("c", 2), ("d", None), ("e", None))
    dispatcher = Dispatcher(engine, [workflow], max_running=5, poll_interval=0.01)
    assert dispatcher.tick() == 4  # "b" waits for agent 1; jobs without an agent all run
    assert dispatcher.tick() == 0  # running jobs are not started twice
    finish(dispatcher, workflow)
    assert dispatcher.tick() == 1
    finish(dispatcher, workflow)
    assert sorted(workflow.started) == ["a", "b", "c", "d", "e"]


def test_dispatcher_takes_workflows_in_priority_order(engine):
    urgent, routine = FakeWorkflow(("urgent", 1)), FakeWorkflow(("routine", 2))
    dispatcher = Dispatcher(engine, [urgent, routine], max_running=1, poll_interval=0.01)
    dispatcher.tick()
    finish(dispatcher, urgent)
    assert (urgent.started, routine.started) == (["urgent"], [])


def test_running_jobs_are_visible_as_activity_and_cleared_afterwards(engine, ids):
    seen: list[list[tuple[int, str]]] = []

    class Peeking:
        done = False

        def pending(self, _session: Session) -> list[Job]:
            return (
                []
                if self.done
                else [Job("qa:7", ids.quinn, self.run), Job("skip:1", None, self.run)]
            )

        def run(self) -> None:
            self.done = True
            with Session(engine) as session:
                seen.append([(a.agent_id, a.about) for a in session.exec(select(Activity))])

    dispatcher = Dispatcher(engine, [Peeking()], max_running=1, poll_interval=0.01)
    dispatcher.tick()
    dispatcher.wait_idle()

    assert seen[0] == [(ids.quinn, "qa:7")]
    with Session(engine) as session:
        assert session.exec(select(Activity)).all() == []


def test_seeding_again_keeps_choices_made_while_running(engine):
    with Session(engine) as session:
        team = session.exec(select(Team).where(Team.name == "Alpha")).one()
        team.theme, team.paused = "nordic-wood", True
        session.add(team)
        session.commit()
    with Session(engine) as session:
        seed(session, fresh_seed())
        session.commit()
    with Session(engine) as session:
        team = session.exec(select(Team).where(Team.name == "Alpha")).one()
        assert (team.theme, team.paused, team.max_agents) == ("nordic-wood", True, 5)


def test_lessons_survive_the_table_rebuild(tmp_path):
    """Version 12 held lessons with a required drill; upgrading keeps every row."""
    from sqlalchemy import text

    from workforce.db import init_db, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    init_db(engine)
    blank_role = "'R', '', '', '', '', '[]', '[]', 0, 0, 0, 'm', 1, 1"
    blank_drill = "3, 'k', 1, 'WORKER', 't', 'l', 's', '{}', '[]', '[]', 1, '2026-12-05'"
    with engine.connect() as connection:
        run = connection.exec_driver_sql
        run("PRAGMA foreign_keys=OFF")
        run(
            "INSERT INTO role (name, purpose, instructions, output_contract, escalation_rules, "
            "allowed_tools, write_scope, internet, can_review, config_editor, model, "
            f"task_budget_usd, max_turns) VALUES ({blank_role})"
        )
        run(
            "INSERT INTO coachdrill (id, key, incident_id, target, title, lesson, situation, "
            f"files, rules, roles, active, created_at) VALUES ({blank_drill})"
        )
        run("ALTER TABLE team DROP COLUMN retired")  # added after version 12
        run("ALTER TABLE team DROP COLUMN key")
        run("ALTER TABLE agent DROP COLUMN model")
        run("ALTER TABLE team DROP COLUMN person_id")
        run("ALTER TABLE agent DROP COLUMN person_id")
        for column in (
            "files",
            "attempts",
            "rerouted",
            "last_failure",
            "ci",
            "ci_since",
            "ci_looked_at",
            "asked_up",
        ):
            run(f"ALTER TABLE task DROP COLUMN {column}")
        run("ALTER TABLE packagerequest DROP COLUMN ecosystem")
        run("ALTER TABLE role DROP COLUMN web_domains")
        run("ALTER TABLE chatmessage DROP COLUMN agent_id")
        run("ALTER TABLE chatmessage DROP COLUMN person_id")
        run("DROP INDEX ix_transcript_charged_to")
        run("ALTER TABLE transcript DROP COLUMN charged_to")
        run("ALTER TABLE team DROP COLUMN flow")
        run("ALTER TABLE team DROP COLUMN intake")
        run("ALTER TABLE team DROP COLUMN asking")
        run("ALTER TABLE team DROP COLUMN handoffs")
        run("ALTER TABLE brief DROP COLUMN notes")
        run("ALTER TABLE brief DROP COLUMN feedback")
        run("ALTER TABLE brief DROP COLUMN plan_round")
        run("ALTER TABLE task DROP COLUMN step_of")
        run("ALTER TABLE task DROP COLUMN step")
        run("ALTER TABLE task DROP COLUMN steps_done")
        run("ALTER TABLE task DROP COLUMN step_target")
        run("ALTER TABLE task DROP COLUMN path")
        run("ALTER TABLE task DROP COLUMN steps_running")
        run("ALTER TABLE notification DROP COLUMN person_id")
        run("ALTER TABLE notification DROP COLUMN attachment")
        run("ALTER TABLE project DROP COLUMN owner_only")
        run("ALTER TABLE directive DROP COLUMN person_id")
        run("DROP TABLE person")
        run("DROP TABLE lesson")
        run(
            "CREATE TABLE lesson (id INTEGER NOT NULL PRIMARY KEY, role_id INTEGER NOT NULL, "
            "drill_id INTEGER NOT NULL, text VARCHAR NOT NULL, created_at DATETIME NOT NULL)"
        )
        run("INSERT INTO lesson VALUES (7, 1, 3, 'Keep it short.', '2026-12-05 10:00:00')")
        run("PRAGMA user_version = 12")
        connection.commit()
    init_db(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id, drill_id, text FROM lesson")).all() == [
            (7, 3, "Keep it short.")
        ]
        connection.exec_driver_sql(
            "INSERT INTO lesson VALUES (8, 1, NULL, 'Mine.', '2026-12-05 10:00:00')"
        )  # the link is optional now


def test_sandbox_setup_says_how_to_download_a_project_it_has_no_copy_of(tmp_path):
    from workforce.sandbox.setup import ProjectSetup, SetupError, install

    project = ProjectSetup(
        name="WorkForce",
        repo_owner="o",
        repo_name="WorkForce",
        default_branch="main",
        setup_command="true",
        deps=[],
    )
    with pytest.raises(SetupError, match="workforce fetch WorkForce"):
        install(project, repos_dir=tmp_path / "repos", deps_dir=tmp_path / "deps")
