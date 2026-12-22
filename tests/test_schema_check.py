"""The API refuses to start on a database the migrations have not brought up to this code (app/models/database.py)."""

import logging
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

from app.models import database

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
HEAD = SCRIPT.get_current_head()


@pytest.fixture
def database_at(monkeypatch):
    def at(revision: str | None):
        engine = create_engine("sqlite://")
        if revision is not None:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
                connection.execute(text("INSERT INTO alembic_version VALUES (:revision)"), {"revision": revision})
        monkeypatch.setattr(database, "engine", engine)

    return at


def test_starts_at_head(database_at):
    database_at(HEAD)
    database.require_current_schema()


def test_refuses_a_database_never_migrated(database_at):
    database_at(None)
    with pytest.raises(RuntimeError, match="at revision none"):
        database.require_current_schema()


def test_refuses_a_database_behind_head(database_at):
    older = SCRIPT.get_revision(HEAD).down_revision
    assert older, "needs at least two revisions"
    database_at(older)
    with pytest.raises(RuntimeError, match=f"at revision {older} but this code needs {HEAD}"):
        database.require_current_schema()


def test_starts_on_a_database_from_a_newer_release(database_at, caplog):
    database_at("0123456789ab")
    with caplog.at_level(logging.WARNING, logger=database.__name__):
        database.require_current_schema()
    assert "newer than this code's head" in caplog.text
