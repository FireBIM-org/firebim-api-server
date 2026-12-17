"""Two API processes admit new users of an unapproved app: together they never go past the user cap. Needs a
PostgreSQL database the test may write to, given as TEST_POSTGRES_URL (for example the compose database:
postgresql://postgres:postgres@localhost:5432/firebim)."""

import multiprocessing
import os
import uuid

import pytest
from sqlalchemy import create_engine, delete
from sqlmodel import Session, select

from app.models.models import OAuthApp, OAuthAppUser

URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL is not set")
CAP = 5


def _admit(url: str, app_id: str, users: list[str], barrier, results) -> None:
    from app.auth.principal import record_app_user
    from app.core.config import settings
    from app.core.errors import ApiError

    settings.UNAPPROVED_APP_USER_CAP = CAP
    engine = create_engine(url)
    admitted = []
    barrier.wait()
    for user_id in users:
        with Session(engine) as db:
            app = db.get(OAuthApp, app_id)
            try:
                record_app_user(db, app, user_id)
                admitted.append(user_id)
            except ApiError:
                pass
    results.put(admitted)


def test_two_processes_never_admit_more_users_than_the_cap():
    engine = create_engine(URL)
    for table in (OAuthApp.__table__, OAuthAppUser.__table__):
        table.create(engine, checkfirst=True)
    app_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(
            OAuthApp(
                id=app_id,
                client_id=f"cap-race-{app_id}",
                name="Race",
                client_type="public",
                owner_type="user",
                owner_id="owner",
            )
        )
        db.commit()
    try:
        context = multiprocessing.get_context("spawn")
        barrier, results = context.Barrier(2), context.Queue()
        users = {side: [f"{side}-{index}" for index in range(3 * CAP)] for side in ("a", "b")}
        processes = [
            context.Process(target=_admit, args=(URL, app_id, users[side], barrier, results)) for side in ("a", "b")
        ]
        for process in processes:
            process.start()
        first, second = results.get(timeout=120), results.get(timeout=120)
        for process in processes:
            process.join(timeout=30)
        with Session(engine) as db:
            recorded = db.exec(select(OAuthAppUser.user_id).where(OAuthAppUser.app_id == app_id)).all()
        assert len(recorded) == CAP
        assert sorted(first + second) == sorted(recorded)
    finally:
        with engine.begin() as connection:
            connection.execute(delete(OAuthAppUser).where(OAuthAppUser.app_id == app_id))
            connection.execute(delete(OAuthApp).where(OAuthApp.id == app_id))
