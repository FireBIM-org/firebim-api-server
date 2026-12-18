"""Replay detection for DPoP proofs shared by every API replica (RFC 9449 section 11.1).

Each accepted proof is recorded in ``dpop_proofs`` until it could no longer be accepted, keyed by a hash of its key's
thumbprint and its ``jti`` (so a client-chosen ``jti`` of any length takes the same space). The insert is atomic: of
two replicas that receive the same proof at the same moment, exactly one records it and the other refuses it.
Rows past their expiry are deleted at most once per CLEANUP_INTERVAL_SECONDS per process.
"""

from __future__ import annotations

import hashlib
import threading
import time
from datetime import UTC, datetime

from sqlalchemy import delete
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine

from app.models import database
from app.models.models import DPoPProof

CLEANUP_INTERVAL_SECONDS = 60.0

_cleanup_lock = threading.Lock()
_next_cleanup = 0.0


def _proof_key(jkt: str, jti: str) -> str:
    return hashlib.sha256(f"{jkt}\n{jti}".encode()).hexdigest()


def _insert(engine: Engine):
    dialect = postgresql if engine.dialect.name == "postgresql" else sqlite
    return dialect.insert(DPoPProof.__table__)


def record_proof(jkt: str, jti: str, expires_at: float, *, engine: Engine | None = None) -> bool:
    """Record a proof; False if it was recorded before (a replay)."""
    engine = engine or database.engine
    _delete_expired(engine)
    statement = (
        _insert(engine)
        .values(key=_proof_key(jkt, jti), expires_at=datetime.fromtimestamp(expires_at, UTC))
        .on_conflict_do_nothing(index_elements=["key"])
    )
    with engine.begin() as connection:
        return connection.execute(statement).rowcount == 1


def _delete_expired(engine: Engine) -> None:
    global _next_cleanup
    now = time.monotonic()
    with _cleanup_lock:
        if now < _next_cleanup:
            return
        _next_cleanup = now + CLEANUP_INTERVAL_SECONDS
    with engine.begin() as connection:
        connection.execute(delete(DPoPProof).where(DPoPProof.expires_at < datetime.now(UTC)))


def reset_cleanup_timer() -> None:
    """Delete expired rows on the next call (tests)."""
    global _next_cleanup
    with _cleanup_lock:
        _next_cleanup = 0.0


__all__ = ["record_proof", "reset_cleanup_timer"]
