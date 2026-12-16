"""get_current_user must not keep a pooled database connection for the rest of the request."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.pool import QueuePool
from sqlmodel import Session, SQLModel, create_engine, select

from app.auth.jwt import get_current_user
from app.auth.principal import PrincipalKind
from app.models.models import User
from tests.auth_helpers import FakeJwksClient, issue_token


@pytest.fixture
def pooled_engine(tmp_path):
    # A real connection pool, unlike the StaticPool the other tests share.
    engine = create_engine(f"sqlite:///{tmp_path / 'auth.db'}", poolclass=QueuePool)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _request(token: str):
    return SimpleNamespace(
        state=SimpleNamespace(), headers={"authorization": f"Bearer {token}"}, method="GET", scope={"path": "/"}
    )


def _authenticate(db: Session, claims: dict) -> tuple[User, SimpleNamespace]:
    request = _request(issue_token(**claims))
    with (
        patch("app.auth.jwt.get_jwks_client", return_value=FakeJwksClient()),
        # Activity tracking opens its own short-lived session; it is tested in its own module.
        patch("app.auth.jwt.record_user_activity", new_callable=AsyncMock) as record_activity,
    ):
        user = asyncio.run(get_current_user(request=request, _credentials=None, db=db))
    record_activity.assert_awaited_once_with(user.id)
    return user, request


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({"sub": "existing", "email": "a@example.org", "preferred_username": "alice"}, id="lookup"),
        pytest.param({"sub": "existing", "email": "new@example.org", "preferred_username": "alice"}, id="sync"),
        pytest.param({"sub": "new", "email": "b@example.org", "preferred_username": "bob"}, id="provision"),
    ],
)
def test_get_current_user_releases_its_connection(pooled_engine, claims):
    with Session(pooled_engine) as setup:
        setup.add(User(subject="existing", username="alice", email="a@example.org", is_active=True))
        setup.commit()

    with Session(pooled_engine) as db:
        user, request = _authenticate(db, claims)

        assert pooled_engine.pool.checkedout() == 0
        assert user.subject == claims["sub"]
        assert user.email == claims["email"]
        assert user.id is not None
        assert user.is_active
        assert request.state.principal.kind is PrincipalKind.USER
        assert request.state.principal.user is user

        # The route can keep using the same request session afterwards.
        assert db.exec(select(User).where(User.id == user.id)).one().email == claims["email"]


def test_a_deactivated_users_token_does_not_record_activity(pooled_engine):
    """get_current_active_user refuses them; their token must not keep moving last_seen_at."""
    with Session(pooled_engine) as setup:
        setup.add(User(subject="gone", username="gone", email="g@example.org", is_active=False))
        setup.commit()

    token = issue_token(sub="gone", email="g@example.org", preferred_username="gone")
    with (
        Session(pooled_engine) as db,
        patch("app.auth.jwt.get_jwks_client", return_value=FakeJwksClient()),
        patch("app.auth.jwt.record_user_activity", new_callable=AsyncMock) as record_activity,
    ):
        user = asyncio.run(get_current_user(request=_request(token), _credentials=None, db=db))
    assert user.is_active is False
    record_activity.assert_not_awaited()
