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


SCHEMA_VERSION = 3


class SchemaMismatchError(RuntimeError):
    pass


def init_db(engine: Engine) -> None:
    """Create the tables in a new database; refuse one made by a different version."""
    with engine.connect() as connection:
        found: int = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        if not inspect(connection).get_table_names():
            SQLModel.metadata.create_all(connection)
            connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
            connection.commit()
        elif found != SCHEMA_VERSION:
            raise SchemaMismatchError(
                f"The database has schema version {found}; this release needs {SCHEMA_VERSION}. "
                "There are no migrations yet: run `workforce reset-db --yes`, then seed again."
            )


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
