"""Alembic environment.

The URL comes from DIRECT_DATABASE_URL (preferred: Neon's non-pooled endpoint, which supports
the session-level features migrations use) or DATABASE_URL. It is never read from alembic.ini.
"""

from logging.config import fileConfig

from alembic import context
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine, pool

from app.database.models import Base
from app.database.session import normalize_database_url

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


class MigrationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    direct_database_url: SecretStr | None = None
    database_url: SecretStr | None = None


def _database_url() -> str:
    override = context.get_x_argument(as_dictionary=True).get("url")
    if override:
        return normalize_database_url(override)
    settings = MigrationSettings()
    for candidate in (settings.direct_database_url, settings.database_url):
        if candidate is not None and candidate.get_secret_value().strip():
            return normalize_database_url(candidate.get_secret_value())
    raise RuntimeError("Set DIRECT_DATABASE_URL or DATABASE_URL before running migrations.")


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(
        _database_url(),
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": 15, "prepare_threshold": None},
    )
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
