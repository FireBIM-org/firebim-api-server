"""get_current_user must not keep a pooled database connection for the rest of the request."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.pool import QueuePool
from sqlmodel import Session, SQLModel, create_engine, select

from app.auth.jwt import get_current_user
from app.models.models import User


@pytest.fixture
def pooled_engine(tmp_path):
    # A real connection pool, unlike the StaticPool the other tests share.
    engine = create_engine(f"sqlite:///{tmp_path / 'auth.db'}", poolclass=QueuePool)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _authenticate(db: Session, claims: dict) -> User:
    jwks_client = MagicMock()
    jwks_client.get_signing_key_from_jwt.return_value = SimpleNamespace(key="unused")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="token")
    request = SimpleNamespace(state=SimpleNamespace())
    with (
        patch("app.auth.jwt.get_jwks_client", return_value=jwks_client),
        patch("app.auth.jwt.jwt.decode", return_value=claims),
        # Activity tracking opens its own short-lived session; it is tested in its own module.
        patch("app.auth.jwt.record_user_activity", new_callable=AsyncMock) as record_activity,
    ):
        user = asyncio.run(get_current_user(request=request, credentials=credentials, db=db))
    assert request.state.token_claims == claims
    record_activity.assert_awaited_once_with(user.id)
    return user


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
        setup.add(User(authentik_sub="existing", username="alice", email="a@example.org", is_active=True))
        setup.commit()

    with Session(pooled_engine) as db:
        user = _authenticate(db, claims)

        assert pooled_engine.pool.checkedout() == 0
        assert user.authentik_sub == claims["sub"]
        assert user.email == claims["email"]
        assert user.id is not None
        assert user.is_active

        # The route can keep using the same request session afterwards.
        assert db.exec(select(User).where(User.id == user.id)).one().email == claims["email"]


def test_a_deactivated_users_token_does_not_record_activity(pooled_engine):
    """get_current_active_user refuses them; their token must not keep moving last_seen_at."""
    with Session(pooled_engine) as setup:
        setup.add(User(authentik_sub="gone", username="gone", email="g@example.org", is_active=False))
        setup.commit()

    jwks_client = MagicMock()
    jwks_client.get_signing_key_from_jwt.return_value = SimpleNamespace(key="unused")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="token")
    claims = {"sub": "gone", "email": "g@example.org", "preferred_username": "gone"}
    with (
        Session(pooled_engine) as db,
        patch("app.auth.jwt.get_jwks_client", return_value=jwks_client),
        patch("app.auth.jwt.jwt.decode", return_value=claims),
        patch("app.auth.jwt.record_user_activity", new_callable=AsyncMock) as record_activity,
    ):
        user = asyncio.run(
            get_current_user(request=SimpleNamespace(state=SimpleNamespace()), credentials=credentials, db=db)
        )
    assert user.is_active is False
    record_activity.assert_not_awaited()
