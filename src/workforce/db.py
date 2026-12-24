"""Database engine and session helpers."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, event, inspect
from sqlmodel import Session, SQLModel, create_engine

from workforce import models  # noqa: F401  (registers tables on SQLModel.metadata)


def make_engine(url: str) -> Engine:
    engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


SCHEMA_VERSION = 39

MIGRATIONS: dict[int, list[str]] = {
    # From version -> statements that bring the database to the next version. New tables
    # need no entry: they are created automatically. Only changes to existing tables do.
    3: ["ALTER TABLE team ADD COLUMN paused BOOLEAN NOT NULL DEFAULT 0"],
    4: ["ALTER TABLE team ADD COLUMN theme VARCHAR NOT NULL DEFAULT 'midnight-neon'"],
    5: [],  # only a new table: drill results
    6: [
        f"ALTER TABLE {table} ADD COLUMN urgent BOOLEAN NOT NULL DEFAULT 0"
        for table in ("directive", "brief", "task")
    ],
    7: [],  # only new tables: incidents, Coach drills, retraining, lessons
    8: [
        "ALTER TABLE project ADD COLUMN checks JSON NOT NULL DEFAULT '{}'",
        "ALTER TABLE project ADD COLUMN setup_command VARCHAR NOT NULL DEFAULT ''",
        "ALTER TABLE project ADD COLUMN deps JSON NOT NULL DEFAULT '[]'",
    ],
    9: ["ALTER TABLE notification RENAME COLUMN telegram_message_id TO message_id"],
    10: [
        "ALTER TABLE project ADD COLUMN protected JSON NOT NULL DEFAULT '[]'",
        "ALTER TABLE role ADD COLUMN config_editor BOOLEAN NOT NULL DEFAULT 0",
    ],
    11: ["ALTER TABLE coachdrill ADD COLUMN roles JSON NOT NULL DEFAULT '[]'"],
    # A lesson the owner adds himself comes from no drill, so the link becomes optional.
    # SQLite cannot relax a column in place: the table is rebuilt with its rows.
    12: [
        "CREATE TABLE lesson_new (id INTEGER NOT NULL PRIMARY KEY, "
        "role_id INTEGER NOT NULL REFERENCES role (id), "
        "drill_id INTEGER REFERENCES coachdrill (id), "
        "text VARCHAR NOT NULL, created_at DATETIME NOT NULL)",
        "INSERT INTO lesson_new SELECT id, role_id, drill_id, text, created_at FROM lesson",
        "DROP TABLE lesson",
        "ALTER TABLE lesson_new RENAME TO lesson",
        "CREATE INDEX ix_lesson_role_id ON lesson (role_id)",
    ],
    13: [],  # only a new table: package requests
    # Versions 15 and 16 added and then took away presentations by email. A database that
    # went through 15 loses the column and table it gained; an older one passes straight by.
    14: ["ALTER TABLE project ADD COLUMN deliver JSON NOT NULL DEFAULT '{}'"],
    15: ["ALTER TABLE project DROP COLUMN deliver", "DROP TABLE IF EXISTS delivery"],
    16: ["ALTER TABLE team ADD COLUMN retired BOOLEAN NOT NULL DEFAULT 0"],
    17: ["ALTER TABLE packagerequest ADD COLUMN ecosystem VARCHAR NOT NULL DEFAULT 'npm'"],
    18: [],  # only a new table: the run queue
    19: ["ALTER TABLE role ADD COLUMN web_domains JSON NOT NULL DEFAULT '[]'"],
    20: [
        "ALTER TABLE chatmessage ADD COLUMN agent_id INTEGER",
        "ALTER TABLE notification ADD COLUMN attachment VARCHAR NOT NULL DEFAULT ''",
    ],
    21: [
        "ALTER TABLE team ADD COLUMN key VARCHAR NOT NULL DEFAULT ''",
        "UPDATE team SET key = name",
    ],
    22: ["ALTER TABLE agent ADD COLUMN model VARCHAR NOT NULL DEFAULT ''"],
    23: ["ALTER TABLE task ADD COLUMN files JSON NOT NULL DEFAULT '[]'"],
    24: [
        "ALTER TABLE task ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE task ADD COLUMN rerouted BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE task ADD COLUMN last_failure VARCHAR NOT NULL DEFAULT ''",
    ],
    25: [
        "ALTER TABLE task ADD COLUMN ci VARCHAR NOT NULL DEFAULT ''",
        "ALTER TABLE task ADD COLUMN ci_since DATETIME",
        "ALTER TABLE task ADD COLUMN ci_looked_at DATETIME",
    ],
    26: ["ALTER TABLE project ADD COLUMN owner_only JSON NOT NULL DEFAULT '[]'"],
    27: [
        "ALTER TABLE team ADD COLUMN person_id INTEGER",
        "ALTER TABLE agent ADD COLUMN person_id INTEGER",
    ],
    28: [
        "ALTER TABLE person ADD COLUMN company VARCHAR NOT NULL DEFAULT ''",
        "ALTER TABLE directive ADD COLUMN person_id INTEGER",
    ],
    29: ["ALTER TABLE task ADD COLUMN asked_up BOOLEAN NOT NULL DEFAULT 0"],
    # A drill outlives the agent whose mistake it came from, so its link to the mistake
    # becomes optional. Other tables point at drills, so links are not checked while the
    # table is rebuilt (see _UNCHECKED), only once every drill is back under the same id.
    30: [
        "CREATE TABLE coachdrill_old AS SELECT * FROM coachdrill",
        "DROP TABLE coachdrill",
        'CREATE TABLE coachdrill (id INTEGER NOT NULL, "key" VARCHAR NOT NULL, '
        "incident_id INTEGER, target VARCHAR(7) NOT NULL, title VARCHAR NOT NULL, "
        "lesson VARCHAR NOT NULL, situation VARCHAR NOT NULL, files JSON, rules JSON, "
        "roles JSON, active BOOLEAN NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id), "
        "FOREIGN KEY(incident_id) REFERENCES incident (id))",
        'INSERT INTO coachdrill (id, "key", incident_id, target, title, lesson, situation, '
        'files, rules, roles, active, created_at) SELECT id, "key", incident_id, target, '
        "title, lesson, situation, files, rules, roles, active, created_at FROM coachdrill_old",
        "DROP TABLE coachdrill_old",
        'CREATE UNIQUE INDEX ix_coachdrill_key ON coachdrill ("key")',
    ],
    31: [
        "ALTER TABLE person ADD COLUMN workspace BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE person ADD COLUMN credential VARCHAR NOT NULL DEFAULT ''",
        "ALTER TABLE person ADD COLUMN monthly_cap_usd FLOAT NOT NULL DEFAULT 0",
        "ALTER TABLE person ADD COLUMN daily_cap_usd FLOAT NOT NULL DEFAULT 0",
        "ALTER TABLE person ADD COLUMN discord_channel INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE chatmessage ADD COLUMN person_id INTEGER",
        "ALTER TABLE notification ADD COLUMN person_id INTEGER",
    ],
    # Each run records whose key paid for it. Earlier runs were paid by their agent's own.
    32: [
        "ALTER TABLE transcript ADD COLUMN charged_to INTEGER",
        "UPDATE transcript SET charged_to = (SELECT CASE WHEN agent.team_id IS NULL "
        "THEN agent.person_id ELSE (SELECT team.person_id FROM team WHERE team.id = "
        "agent.team_id) END FROM agent WHERE agent.id = transcript.agent_id)",
        "CREATE INDEX ix_transcript_charged_to ON transcript (charged_to)",
    ],
    33: [
        "ALTER TABLE team ADD COLUMN flow JSON",
        "ALTER TABLE task ADD COLUMN step_of INTEGER",
        "ALTER TABLE task ADD COLUMN step VARCHAR NOT NULL DEFAULT ''",
        "ALTER TABLE task ADD COLUMN steps_done JSON",
        "ALTER TABLE task ADD COLUMN step_target VARCHAR NOT NULL DEFAULT ''",
    ],
    # A task keeps the path it started on; steps going on at once. Old team flows are
    # read as they are (see ``flow.upgrade``).
    34: [
        "ALTER TABLE task ADD COLUMN path JSON",
        "ALTER TABLE task ADD COLUMN steps_running JSON",
    ],
    # How a request comes in, per team; notes and the owner's feedback on a brief.
    35: [
        "ALTER TABLE team ADD COLUMN intake JSON",
        "ALTER TABLE brief ADD COLUMN notes JSON",
        "ALTER TABLE brief ADD COLUMN feedback VARCHAR NOT NULL DEFAULT ''",
    ],
    36: ["ALTER TABLE team ADD COLUMN asking JSON"],  # how a question travels, per team
    37: ["ALTER TABLE team ADD COLUMN handoffs JSON"],  # who hands a team work
    38: ["ALTER TABLE brief ADD COLUMN plan_round INTEGER NOT NULL DEFAULT 0"],
}
_REBUILDS = {12: "lesson", 30: "coachdrill"}  # versions that apply only if the table exists
_UNCHECKED = {30}  # rebuilds of a table others point at
_OLDEST_MIGRATABLE = min(MIGRATIONS)


class SchemaMismatchError(RuntimeError):
    pass


def init_db(engine: Engine) -> None:
    """Create a new database, or upgrade an existing one in place, keeping its data."""
    with engine.connect() as connection:
        found: int = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        is_new = not inspect(connection).get_table_names()
        if not is_new and not _OLDEST_MIGRATABLE <= found <= SCHEMA_VERSION:
            raise SchemaMismatchError(
                f"The database has schema version {found}; this release needs {SCHEMA_VERSION} "
                f"and can only upgrade from version {_OLDEST_MIGRATABLE} or later. "
                "Run `workforce reset-db --yes`, then seed again."
            )
        if not is_new:
            for version in range(found, SCHEMA_VERSION):
                # A table newer than the database is created below, already current.
                tables = inspect(connection).get_table_names()
                if _REBUILDS.get(version, tables[0]) not in tables:
                    continue
                if version in _UNCHECKED:
                    # Links can only be switched off between transactions.
                    connection.commit()
                    connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
                for statement in MIGRATIONS[version]:
                    altered = statement.split()[2] if statement.startswith("ALTER") else None
                    if altered is None or altered in inspect(connection).get_table_names():
                        connection.exec_driver_sql(statement)
                if version in _UNCHECKED:
                    connection.commit()
                    connection.exec_driver_sql("PRAGMA foreign_keys = ON")
                    # Only links to the rebuilt table are this upgrade's to keep whole.
                    rebuilt = _REBUILDS[version]
                    checked = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                    broken = [row for row in checked if row[2] == rebuilt]
                    if broken:
                        raise SchemaMismatchError(f"Upgrade {version} left broken links: {broken}")
        SQLModel.metadata.create_all(connection)
        connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """A session that commits on success and rolls back on error."""
    with Session(engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
