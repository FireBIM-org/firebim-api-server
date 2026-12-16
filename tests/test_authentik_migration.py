"""The Authentik migration script (scripts/migrate_authentik_users.py), against the fake Keycloak."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.models import User
from tests.fake_keycloak import FakeKeycloak

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "migrate_authentik_users", ROOT / "scripts" / "migrate_authentik_users.py"
)
migration = importlib.util.module_from_spec(_spec)
sys.modules["migrate_authentik_users"] = migration  # dataclasses look their module up there
_spec.loader.exec_module(migration)

EXAMPLE_EXPORT = ROOT / "scripts" / "fixtures" / "authentik-export.example.json"


@pytest.fixture
def keycloak():
    fake = FakeKeycloak()
    fake.add_user("dev@firebim.test", "dev@firebim.test", user_id="kc-dev")
    return fake


def _run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture
def api_users(session):
    for username in ("ingrid.holm", "jonas.lund", "olaf.berg"):
        session.add(User(authentik_sub=f"ak-{username}", username=username, email=f"{username}@firebim.test"))
    session.commit()


def test_migration_dry_run_writes_nothing(keycloak, session, api_users):
    users = migration.load_export(EXAMPLE_EXPORT)
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=True))
    assert summary.created == ["ingrid.holm", "jonas.lund", "maria.santos", "olaf.berg"]
    assert summary.admins_added == ["ingrid.holm"]
    assert summary.subjects_set == ["ingrid.holm", "jonas.lund", "olaf.berg"]
    assert summary.no_local_user == ["maria.santos"]
    assert set(keycloak.users) == {"kc-dev"}
    assert all(user.subject is None for user in session.exec(select(User)).all())
    assert not any(
        request.method in ("POST", "PUT") for request in keycloak.requests if "/token" not in str(request.url)
    )


def test_migration_creates_users_links_subjects_and_is_idempotent(keycloak, session, api_users, capsys):
    keycloak.add_user("jonas.lund", "jonas.lund@firebim.test", user_id="kc-jonas")  # already in Keycloak
    users = migration.load_export(EXAMPLE_EXPORT)
    admin = keycloak.admin()
    summary = _run(migration.migrate(users, admin, session, dry_run=False))

    assert summary.created == ["ingrid.holm", "maria.santos", "olaf.berg"]
    assert summary.reused == ["jonas.lund"]
    assert summary.errors == [] and summary.conflicts == []
    by_name = {user["username"]: user for user in keycloak.users.values()}
    assert by_name["olaf.berg"]["enabled"] is False
    assert "credentials" not in by_name["ingrid.holm"]  # no password: they use "Forgot password"
    assert keycloak.group_members["group-admins"] == {by_name["ingrid.holm"]["id"]}
    # The admin sets up a one-time code at the first sign-in; the admin pages refuse an account without one.
    assert by_name["ingrid.holm"]["requiredActions"] == ["CONFIGURE_TOTP"]
    assert "requiredActions" not in by_name["jonas.lund"]
    local = {user.username: user for user in session.exec(select(User)).all()}
    assert local["jonas.lund"].subject == "kc-jonas"
    assert local["ingrid.holm"].subject == by_name["ingrid.holm"]["id"]
    assert local["ingrid.holm"].authentik_sub == "ak-ingrid.holm"  # kept for rollback
    assert [entry["username"] for entry in summary.to_email] == ["ingrid.holm", "jonas.lund", "maria.santos"]

    again = _run(migration.migrate(users, admin, session, dry_run=False))
    assert again.created == []
    assert again.reused == ["ingrid.holm", "jonas.lund", "maria.santos", "olaf.berg"]
    assert again.subjects_already_set == ["ingrid.holm", "jonas.lund", "olaf.berg"]
    assert len(keycloak.users) == 5

    migration.print_summary(again)
    out = capsys.readouterr().out
    assert "Forgot password" in out and "maria.santos <maria.santos@acme.test>" in out


def test_migration_reuses_a_keycloak_user_found_by_email(keycloak, session, api_users):
    keycloak.add_user("ingrid.holm@firebim.test", "ingrid.holm@firebim.test", user_id="kc-ingrid")
    users = [migration.ExportedUser("ingrid.holm", "ingrid.holm@firebim.test", True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.reused == ["ingrid.holm"]
    assert session.exec(select(User).where(User.username == "ingrid.holm")).one().subject == "kc-ingrid"


def test_migration_reports_a_local_subject_it_would_overwrite(keycloak, session):
    session.add(User(subject="something-else", username="jonas.lund", email="j@firebim.test"))
    session.commit()
    users = [migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.conflicts == ["jonas.lund: users.subject is already something-else"]
    assert session.exec(select(User)).one().subject == "something-else"


def test_migration_needs_the_admin_group(keycloak, session, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_GROUP", "no-such-group")
    users = [migration.ExportedUser("a", "a@firebim.test", True, True)]
    with pytest.raises(migration.AuthServerError):
        _run(migration.migrate(users, keycloak.admin(), session, dry_run=True))


def test_load_export_rejects_bad_input(tmp_path):
    path = tmp_path / "export.json"
    path.write_text(json.dumps({"username": "x"}))
    with pytest.raises(ValueError):
        migration.load_export(path)
    path.write_text(json.dumps([{"username": " "}]))
    with pytest.raises(ValueError):
        migration.load_export(path)
