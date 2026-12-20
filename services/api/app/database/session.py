"""Database connection management (SQLAlchemy 2 + psycopg 3).

Design notes (see docs/decisions/0005-database-driver-and-neon-pooling.md):

* A synchronous engine is used and called from async code through a worker thread. psycopg's
  async mode cannot run on Windows' default Proactor event loop, and Phase 01 database work
  is tiny (health checks and health records).
* ``DATABASE_URL`` should be Neon's *pooled* connection string (PgBouncer, transaction mode).
  Server-side prepared statements are therefore disabled (``prepare_threshold=None``).
* ``DIRECT_DATABASE_URL`` (non-pooled) is used for migrations only.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

APPLICATION_NAME = "wilsoft-quant-api"


def normalize_database_url(url: str) -> str:
    """Force the psycopg 3 driver for ``postgres://`` / ``postgresql://`` URLs."""

    if url.startswith("postgres://"):  # legacy alias some hosts still emit
        url = "postgresql://" + url.removeprefix("postgres://")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise ValueError("Only PostgreSQL database URLs are supported")
    if parsed.drivername != "postgresql+psycopg":
        parsed = parsed.set(drivername="postgresql+psycopg")
    return parsed.render_as_string(hide_password=False)


def database_name(url: str) -> str | None:
    return make_url(url).database


class Database:
    def __init__(
        self,
        url: str,
        *,
        connect_timeout_seconds: int = 10,
        pool_size: int = 5,
        max_overflow: int = 5,
    ) -> None:
        self.engine: Engine = create_engine(
            normalize_database_url(url),
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=connect_timeout_seconds,
            # Neon closes idle connections; recycle before that happens.
            pool_recycle=300,
            connect_args={
                "connect_timeout": connect_timeout_seconds,
                "prepare_threshold": None,
                "application_name": APPLICATION_NAME,
            },
        )
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """A unit of work: commits on success, rolls back on any exception."""

        with self._sessions.begin() as session:
            yield session

    def ping(self) -> None:
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def dispose(self) -> None:
        self.engine.dispose()
