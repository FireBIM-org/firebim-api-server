import logging
import os

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlmodel import Session, create_engine

from alembic import command
from app.core.config import settings

logger = logging.getLogger(__name__)

# Get PostgreSQL connection details from environment variables
POSTGRES_USER = settings.POSTGRES_USER
POSTGRES_PASSWORD = settings.POSTGRES_PASSWORD.get_secret_value()
POSTGRES_HOST = settings.POSTGRES_HOST
POSTGRES_PORT = settings.POSTGRES_PORT
POSTGRES_DB = settings.POSTGRES_DB

DATABASE_URL = f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"

# Create the SQLModel engine. pre_ping replaces pooled connections that died
# when Postgres restarted or failed over (CNPG does this on every upgrade),
# instead of failing the next request that checks one out.
engine = create_engine(DATABASE_URL, pool_pre_ping=True)


def get_db():
    """
    Dependency for database session management.
    Creates a new database session for each request, and closes it when the request is finished.
    """
    with Session(engine) as session:
        yield session


def _alembic_config() -> Config:
    # database.py is in app/models/, so we go up two levels to reach firebim-api-server/ (/app in the image)
    current_dir = os.path.dirname(os.path.abspath(__file__))
    root_dir = os.path.abspath(os.path.join(current_dir, "..", ".."))
    ini_path = os.path.join(root_dir, "alembic.ini")

    if not os.path.exists(ini_path):
        logger.error(f"alembic.ini not found at {ini_path}")
        # Fallback to current working directory
        ini_path = "alembic.ini"
        if not os.path.exists(ini_path):
            raise FileNotFoundError("Could not find alembic.ini")

    return Config(ini_path)


def require_current_schema() -> None:
    """Refuse to start on a database that lacks migrations this code needs.

    Only the migrations make the schema (`alembic upgrade head`; deployments run it as a Job before the API rolls
    out), so a database behind this code's head means they did not run. A database ahead of it, at a revision this
    code does not know, was migrated by a newer release: the migrations keep the previous release working, so a
    rollback or an old pod restarting during a rollout still starts."""
    script = ScriptDirectory.from_config(_alembic_config())
    head = script.get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current == head:
        return
    if current is not None and current not in {revision.revision for revision in script.walk_revisions()}:
        logger.warning("Database is at revision %s, newer than this code's head %s", current, head)
        return
    raise RuntimeError(
        f"The database is at revision {current or 'none'} but this code needs {head}: run `alembic upgrade head`"
    )


def run_migrations():
    """Run alembic migrations programmatically"""
    logger.info("Running database migrations")
    command.upgrade(_alembic_config(), "head")
    logger.info("Database migrations completed successfully")
