import os

import pytest

# Set required environment variables before importing app
os.environ["POSTGRES_HOST"] = "localhost"
os.environ["POSTGRES_PORT"] = "5433"
os.environ["POSTGRES_USER"] = "testuser"
os.environ["POSTGRES_PASSWORD"] = "testpass"
os.environ["POSTGRES_DB"] = "testdb"
os.environ["S3_ENDPOINT_URL"] = "http://localhost:9000"
os.environ["S3_BUCKET_NAME"] = "test-bucket"
os.environ["S3_ACCESS_KEY_ID"] = "test-access-key"
os.environ["S3_SECRET_ACCESS_KEY"] = "test-secret-key"
os.environ["S3_REGION"] = "us-east-1"
os.environ["CELERY_BROKER_URL"] = "redis://localhost:6379/0"
os.environ["CELERY_RESULT_BACKEND"] = "redis://localhost:6379/0"
# The app-wide limiter would be shared by every test; the middleware has its own tests on dedicated apps.
os.environ["RATE_LIMIT_ENABLED"] = "false"
# Tests drive the reconcile explicitly (tests/test_storage_reconcile.py).
os.environ["STORAGE_RECONCILE_ON_STARTUP"] = "false"

from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, StaticPool, create_engine

from app.auth.jwt import get_current_active_user, get_current_principal
from app.auth.principal import Principal, PrincipalKind
from app.auth.scopes import API_SCOPES
from app.main import app
from app.models.database import get_db
from app.models.models import User

# Remove py_pglite dependencies as they require npm
# from py_pglite.manager import PGliteManager
# from py_pglite.config import PGliteConfig


@pytest.fixture(scope="session")
def engine():
    """The test database: PostgreSQL when TEST_POSTGRES_URL is set (as in CI), else an in-memory sqlite database.

    The PostgreSQL database must be one the tests may empty: every test creates and drops all tables in it.
    """
    url = os.environ.get("TEST_POSTGRES_URL")
    if url:
        engine = create_engine(url)
        # Tables left by an interrupted run would make the first create_all a no-op on an outdated schema.
        SQLModel.metadata.drop_all(engine)
        yield engine
        engine.dispose()
        return

    # check_same_thread=False is needed for sqlite in multi-threaded environments like FastAPI tests
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    yield engine


@pytest.fixture(name="session")
def session_fixture(engine: Engine):
    # Create all tables for each test
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        yield session

    # Drop all tables after each test to ensure isolation
    SQLModel.metadata.drop_all(engine)


@pytest.fixture(name="test_user")
def test_user_fixture(session: Session):
    user = User(subject="test-sub", username="testuser", email="test@example.org", is_active=True)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture(name="client")
def client_fixture(session: Session, test_user: User, engine: Engine):
    def get_db_override():
        yield session

    def get_current_active_user_override():
        return test_user

    app.dependency_overrides[get_db] = get_db_override
    # We need to override get_current_active_user from app.api.models
    # But it is imported from app.auth.jwt
    from app.auth.jwt import get_current_active_user

    app.dependency_overrides[get_current_active_user] = get_current_active_user_override

    with (
        patch("app.models.database.engine", engine),
        patch("app.api.health.engine", engine),
        patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get,
        # Startup must not touch a real database or S3 (seeding uses its own S3 clients).
        patch("app.main.init_db", return_value=None),
        patch("app.main.bootstrap_default_ontologies", return_value=[]),
        patch("app.main.bootstrap_default_demo_content", return_value=[]),
    ):
        # Mock httpx for health check
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"issuer": "http://mock-auth"}
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        with TestClient(app, raise_server_exceptions=False) as client:
            yield client

    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def storage_accounting(engine: Engine):
    """Storage accounting (app/storage/quota.py) runs against the in-memory test database, starting from zero."""
    from app.storage import quota

    quota.set_accounting_engine(engine)
    SQLModel.metadata.create_all(engine, tables=list(quota.ACCOUNTING_TABLES))
    yield engine
    quota.set_accounting_engine(None)
    SQLModel.metadata.drop_all(engine, tables=list(quota.ACCOUNTING_TABLES))


@pytest.fixture(autouse=True)
def mock_s3():
    with (
        patch("app.core.s3.s3_client") as mock,
        patch("app.main.s3_client", mock),
        patch("app.api.models.s3_client", mock),
        patch("app.api.ids.s3_client", mock),
        patch("app.api.health.s3_client", mock),
    ):
        yield mock


@pytest.fixture(autouse=True)
def mock_celery():
    # Use where it is imported in the code being tested
    with patch("app.api.models.celery_app") as mock, patch("app.api.health.celery_app", mock):
        # Mock celery_app.send_task to return a mock task with an id
        mock_task = MagicMock()
        mock_task.id = "test-task-id"
        mock.send_task.return_value = mock_task
        yield mock


def full_scope_principal(user) -> Principal:
    """A first-party user principal with every API scope (not the admin scope, not in the admin group)."""
    return Principal(
        kind=PrincipalKind.USER,
        user=user,
        subject=getattr(user, "subject", None) or "test-sub",
        client_id="firebim-web",
        scopes=frozenset(API_SCOPES),
    )


async def _principal_for_overridden_user(request: Request, user=Depends(get_current_active_user)) -> Principal:
    """Tests that override get_current_active_user get a full-scope principal for that user, unless the override (or
    the real get_current_user) put a principal on the request."""
    principal = getattr(request.state, "principal", None)
    return principal if isinstance(principal, Principal) else full_scope_principal(user)


@pytest.fixture(autouse=True)
def principal_for_overridden_user(monkeypatch):
    """Install _principal_for_overridden_user on the app and on every FastAPI app a test builds, so the many tests that
    only override get_current_active_user pass the scope checks. Tests of the checks themselves put a principal on
    the request (tests/auth_helpers.py) or remove the override."""
    original_init = FastAPI.__init__

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.dependency_overrides[get_current_principal] = _principal_for_overridden_user

    monkeypatch.setattr(FastAPI, "__init__", init)
    app.dependency_overrides[get_current_principal] = _principal_for_overridden_user
    yield
    app.dependency_overrides.pop(get_current_principal, None)
