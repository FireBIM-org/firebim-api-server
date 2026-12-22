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

from botocore.endpoint import Endpoint
from botocore.exceptions import ClientError
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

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
    """The test database, PostgreSQL as in production: TEST_POSTGRES_URL (`make test` starts one in Docker).

    The tests empty it: the schema is rebuilt once per run and every table is emptied after each test.
    """
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.exit(
            "TEST_POSTGRES_URL is not set. Run `make test`, which starts a throwaway PostgreSQL in Docker, or see "
            "'Running the tests' in the README.",
            returncode=4,
        )
    engine = create_engine(url)
    if "test" not in (engine.url.database or ""):
        pytest.exit(f"Refusing to empty database {engine.url.database!r}: its name must contain 'test'.", returncode=4)
    # Rebuilt each run, so tables left by an older run or schema never linger.
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def empty_database(engine: Engine):
    """Every test starts on empty tables. Deletes rather than truncates: much faster on tables this small."""
    yield
    with engine.begin() as connection:
        # A connection left in a transaction by the test would otherwise block this forever.
        connection.execute(text("SET LOCAL lock_timeout = '10s'"))
        for table in reversed(SQLModel.metadata.sorted_tables):
            connection.execute(table.delete())


@pytest.fixture(name="session")
def session_fixture(engine: Engine):
    with Session(engine) as session:
        yield session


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
def no_s3_network(monkeypatch):
    """An S3 client the test did not mock fails at once, as if S3 were down, instead of connecting to the endpoint
    (5 attempts of up to 5 s each, about 25 s per call where nothing answers). Stubbed clients never get here."""

    def refuse(self, operation_model, request_dict):
        error = {"Error": {"Code": "NoNetworkInTests", "Message": "the tests make no S3 requests"}}
        raise ClientError(error, operation_model.name)

    monkeypatch.setattr(Endpoint, "make_request", refuse)


@pytest.fixture(autouse=True)
def storage_accounting(engine: Engine):
    """Storage accounting (app/storage/quota.py) runs against the test database, starting from zero."""
    from app.storage import quota

    quota.set_accounting_engine(engine)
    yield engine
    quota.set_accounting_engine(None)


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
