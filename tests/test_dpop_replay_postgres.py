"""Two API processes share DPoP replay detection. Needs a PostgreSQL database the test may write to, given as
TEST_POSTGRES_URL (for example the compose database: postgresql://postgres:postgres@localhost:5432/firebim)."""

import multiprocessing
import os
import time
import uuid

import pytest
from sqlalchemy import create_engine, delete

from app.auth.dpop_replay import _proof_key
from app.models.models import DPoPProof

URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL is not set")
RACE_KEY = "test-race-key"


def _race(url: str, jtis: list[str], barrier, results) -> None:
    from app.auth.dpop_replay import record_proof

    engine = create_engine(url)
    barrier.wait()
    results.put({jti: record_proof(RACE_KEY, jti, time.time() + 60, engine=engine) for jti in jtis})


def test_two_processes_accept_each_proof_once():
    engine = create_engine(URL)
    DPoPProof.__table__.create(engine, checkfirst=True)
    jtis = [str(uuid.uuid4()) for _ in range(300)]
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(2), context.Queue()
    # One goes through the proofs forwards and the other backwards, so they collide on the ones in the middle.
    processes = [context.Process(target=_race, args=(URL, order, barrier, results)) for order in (jtis, jtis[::-1])]
    for process in processes:
        process.start()
    first, second = results.get(timeout=120), results.get(timeout=120)
    for process in processes:
        process.join(timeout=30)
    # Every proof was accepted by exactly one of the two processes, and each process accepted some.
    assert [first[jti] != second[jti] for jti in jtis] == [True] * len(jtis)
    assert 0 < sum(first.values()) < len(jtis)
    with engine.begin() as connection:
        connection.execute(delete(DPoPProof).where(DPoPProof.key.in_([_proof_key(RACE_KEY, jti) for jti in jtis])))
