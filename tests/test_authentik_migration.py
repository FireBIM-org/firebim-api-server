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
    assert summary.names_set == [
        "ingrid.holm: first name Ingrid, last name Holm",
        "jonas.lund: first name Jonas",
        "maria.santos: first name Maria dos, last name Santos",
    ]
    assert summary.no_last_name == ["jonas.lund", "olaf.berg"]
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
    assert (by_name["ingrid.holm"]["firstName"], by_name["ingrid.holm"]["lastName"]) == ("Ingrid", "Holm")
    assert (by_name["maria.santos"]["firstName"], by_name["maria.santos"]["lastName"]) == ("Maria dos", "Santos")
    assert "lastName" not in by_name["olaf.berg"] and "firstName" not in by_name["olaf.berg"]
    # jonas.lund already had an account without names: it gets the export's one-word name as its first name.
    assert by_name["jonas.lund"]["firstName"] == "Jonas" and "lastName" not in by_name["jonas.lund"]
    assert "credentials" not in by_name["ingrid.holm"]  # no password: they use "Forgot password"
    # Created accounts with an address count as verified, so the reset mail is the only mail.
    assert all(by_name[name]["emailVerified"] is True for name in ("ingrid.holm", "maria.santos", "olaf.berg"))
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
    assert again.names_set == []
    assert again.no_last_name == ["jonas.lund", "olaf.berg"]
    assert len(keycloak.users) == 5

    migration.print_summary(again)
    out = capsys.readouterr().out
    assert "Forgot password" in out and "maria.santos <maria.santos@acme.test>" in out


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Ingrid Holm", ("Ingrid", "Holm")),
        ("  Maria \t dos   Santos ", ("Maria dos", "Santos")),
        ("Jonas", ("Jonas", None)),
        ("   ", (None, None)),
        (None, (None, None)),
    ],
)
def test_split_name_at_the_last_space(name, expected):
    assert migration.split_name(name) == expected


def test_migration_never_overwrites_a_name_and_fills_in_a_missing_one(keycloak, session):
    named = keycloak.add_user("ingrid.holm", "ingrid.holm@firebim.test")
    keycloak.users[named]["lastName"] = "Holm-Berg"  # one name is enough to leave the account's names alone
    unnamed = keycloak.add_user("jonas.lund", "jonas.lund@firebim.test")
    users = [
        migration.ExportedUser("ingrid.holm", "ingrid.holm@firebim.test", True, False, "Ingrid Holm"),
        migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False, "Jonas Lund"),
    ]
    admin = keycloak.admin()

    dry = _run(migration.migrate(users, admin, session, dry_run=True))
    assert dry.names_set == ["jonas.lund: first name Jonas, last name Lund"]
    assert "firstName" not in keycloak.users[unnamed]
    assert not any(request.method == "PUT" for request in keycloak.requests)

    summary = _run(migration.migrate(users, admin, session, dry_run=False))
    assert summary.names_set == ["jonas.lund: first name Jonas, last name Lund"]
    assert summary.no_last_name == []
    assert "firstName" not in keycloak.users[named] and keycloak.users[named]["lastName"] == "Holm-Berg"
    assert (keycloak.users[unnamed]["firstName"], keycloak.users[unnamed]["lastName"]) == ("Jonas", "Lund")


def test_an_account_without_an_address_is_not_verified(keycloak, session):
    users = [migration.ExportedUser("no.mail", None, True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.created == ["no.mail"]
    created = next(user for user in keycloak.users.values() if user["username"] == "no.mail")
    assert created["emailVerified"] is False and "email" not in created


def test_migration_reuses_a_keycloak_user_found_by_email(keycloak, session, api_users):
    keycloak.add_user("ingrid.holm@firebim.test", "ingrid.holm@firebim.test", user_id="kc-ingrid")
    users = [migration.ExportedUser("ingrid.holm", "ingrid.holm@firebim.test", True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.reused == ["ingrid.holm"]
    assert session.exec(select(User).where(User.username == "ingrid.holm")).one().subject == "kc-ingrid"


def _writes(keycloak):
    return [f"{r.method} {r.url.path}" for r in keycloak.requests if r.method != "GET" and "/token" not in str(r.url)]


def test_a_local_subject_that_is_no_keycloak_user_is_a_conflict(keycloak, session):
    session.add(User(subject="something-else", username="jonas.lund", email="j@firebim.test"))
    session.commit()
    users = [migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.conflicts == ["jonas.lund: users.subject is something-else, which is no Keycloak user"]
    assert session.exec(select(User)).one().subject == "something-else"
    assert _writes(keycloak) == []


def test_a_username_match_with_another_subject_grants_nothing(keycloak, session):
    # A local administrator already linked to one account; the username finds a second account with another address.
    first = keycloak.add_user("ingrid.holm@firebim.test", "ingrid.holm@firebim.test", user_id="kc-ingrid")
    keycloak.add_user("ingrid.holm", "someone@elsewhere.test", user_id="kc-other")
    session.add(
        User(subject=first, authentik_sub="ak-ingrid", username="ingrid.holm", email="ingrid.holm@firebim.test")
    )
    session.add(User(authentik_sub="ak-jonas", username="jonas.lund", email="jonas.lund@firebim.test"))
    session.commit()
    users = [
        migration.ExportedUser("ingrid.holm", "ingrid.holm@firebim.test", True, True, "Ingrid Holm", "ak-ingrid"),
        migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, True, "Jonas Lund", "ak-jonas"),
    ]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.conflicts == [
        "ingrid.holm: users.subject is kc-ingrid, but the username or address match Keycloak user kc-other"
    ]
    # A failed plan writes nothing at all: no account, group, name, required action or local subject.
    assert _writes(keycloak) == []
    assert keycloak.group_members.get("group-admins", set()) == set()
    assert len(keycloak.users) == 3
    assert session.exec(select(User).where(User.username == "jonas.lund")).one().subject is None


@pytest.mark.parametrize(
    ("setup", "users", "conflict"),
    [
        (
            lambda kc: kc.add_user("jonas.lund", "jonas@elsewhere.test", user_id="kc-x"),
            [("jonas.lund", "jonas.lund@firebim.test")],
            "jonas.lund: Keycloak user kc-x matches but has another address (jonas@elsewhere.test)",
        ),
        (
            lambda kc: kc.add_user(
                "jonas.lund@firebim.test", "jonas.lund@firebim.test", user_id="kc-x", email_verified=False
            ),
            [("jonas.lund", "jonas.lund@firebim.test")],
            "jonas.lund: Keycloak user kc-x has this address, but it is not verified",
        ),
        (
            lambda kc: (
                kc.add_user("jonas.lund", "a@firebim.test", user_id="kc-a"),
                kc.add_user("jonas.lund@firebim.test", "jonas.lund@firebim.test", user_id="kc-b"),
            ),
            [("jonas.lund", "jonas.lund@firebim.test")],
            "jonas.lund: the username and the address match different Keycloak users (kc-a, kc-b)",
        ),
        (
            lambda kc: None,
            [("jonas.lund", "jonas.lund@firebim.test"), ("Jonas.Lund", "other@firebim.test")],
            "the export has the username jonas.lund 2 times",
        ),
    ],
    ids=["another-address", "unverified", "two-accounts", "duplicate-in-export"],
)
def test_ambiguous_matches_are_conflicts_and_nothing_is_written(keycloak, session, setup, users, conflict):
    setup(keycloak)
    exported = [migration.ExportedUser(username, email, True, True) for username, email in users]
    summary = _run(migration.migrate(exported, keycloak.admin(), session, dry_run=False))
    assert conflict in summary.conflicts
    assert _writes(keycloak) == []


def test_an_account_already_linked_to_another_local_user_is_a_conflict(keycloak, session):
    account = keycloak.add_user("jonas.lund@firebim.test", "jonas.lund@firebim.test", user_id="kc-jonas")
    session.add(User(subject=account, username="jonas", email="jonas.lund@firebim.test"))
    session.add(User(username="jonas.lund", email="jonas.lund@firebim.test"))
    session.commit()
    users = [migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=True))
    assert summary.conflicts == ["jonas.lund: Keycloak user kc-jonas is already linked to the API user jonas"]


def test_two_export_rows_on_one_account_are_a_conflict(keycloak, session):
    account = keycloak.add_user("jonas.lund@firebim.test", "jonas.lund@firebim.test", user_id="kc-jonas")
    users = [
        migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False),
        migration.ExportedUser("jlund", "jl@firebim.test", True, False),
    ]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False, resolutions={"jlund": account}))
    assert summary.conflicts == ["jonas.lund, jlund would all be linked to Keycloak user kc-jonas"]
    assert _writes(keycloak) == []


def test_the_resolutions_file_settles_conflicts_and_a_rerun_honours_it(keycloak, session, tmp_path):
    keycloak.add_user("jonas.lund", "jonas@elsewhere.test", user_id="kc-jonas")  # the operator confirms it is him
    keycloak.add_user("olaf.berg@firebim.test", "olaf.berg@firebim.test", user_id="kc-olaf", email_verified=False)
    session.add(User(username="jonas.lund", email="jonas.lund@firebim.test"))
    session.commit()
    users = [
        migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False),
        migration.ExportedUser("olaf.berg", "olaf.berg@firebim.test", True, False),
    ]
    assert len(_run(migration.migrate(users, keycloak.admin(), session, dry_run=True)).conflicts) == 2
    path = tmp_path / "resolutions.json"
    path.write_text(json.dumps({"jonas.lund": "kc-jonas", "olaf.berg": "skip"}))
    resolutions = migration.load_resolutions(path, users)
    for _ in range(2):
        summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False, resolutions=resolutions))
        assert summary.conflicts == [] and summary.errors == []
        assert summary.reused == ["jonas.lund"] and summary.skipped == ["olaf.berg"]
    assert session.exec(select(User)).one().subject == "kc-jonas"
    path.write_text(json.dumps({"someone": "skip"}))
    with pytest.raises(ValueError):
        migration.load_resolutions(path, users)


def test_an_inactive_admin_gets_no_admin_rights(keycloak, session):
    users = [migration.ExportedUser("olaf.berg", "olaf.berg@firebim.test", False, True)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.inactive_admins == ["olaf.berg"] and summary.admins_added == []
    assert keycloak.group_members.get("group-admins", set()) == set()


def test_the_local_user_is_found_by_its_authentik_subject(keycloak, session):
    session.add(User(authentik_sub="ak-1", username="renamed-in-firebim", email="x@firebim.test"))
    session.add(User(authentik_sub="ak-2", username="ingrid.holm", email="y@firebim.test"))
    session.commit()
    users = [migration.ExportedUser("ingrid.holm", "ingrid.holm@firebim.test", True, False, None, "ak-1")]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.subjects_set == ["ingrid.holm"]
    rows = {user.authentik_sub: user for user in session.exec(select(User)).all()}
    assert rows["ak-1"].subject is not None and rows["ak-2"].subject is None


def test_a_rerun_after_a_partial_run_reuses_the_created_account(keycloak, session):
    # The first run created the account, then stopped before linking the local user.
    keycloak.add_user("jonas.lund@firebim.test", "jonas.lund@firebim.test", user_id="kc-jonas")
    session.add(User(username="jonas.lund", email="jonas.lund@firebim.test"))
    session.commit()
    users = [migration.ExportedUser("jonas.lund", "jonas.lund@firebim.test", True, False)]
    summary = _run(migration.migrate(users, keycloak.admin(), session, dry_run=False))
    assert summary.reused == ["jonas.lund"] and summary.subjects_set == ["jonas.lund"]
    assert session.exec(select(User)).one().subject == "kc-jonas"


def test_a_conflict_alone_fails_the_run(keycloak, session, monkeypatch, tmp_path):
    from app.auth import authz_server_admin
    from app.models import database

    keycloak.add_user("jonas.lund", "jonas@elsewhere.test", user_id="kc-x")
    export = tmp_path / "export.json"
    export.write_text(json.dumps([{"username": "jonas.lund", "email": "jonas.lund@firebim.test"}]))
    monkeypatch.setattr(authz_server_admin, "get_auth_server_admin", keycloak.admin)
    monkeypatch.setattr(database, "engine", session.get_bind())
    assert migration.main([str(export)]) == 1
    assert _writes(keycloak) == []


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
    path.write_text(json.dumps([{"username": "x", "name": ["X", "Y"]}]))
    with pytest.raises(ValueError):
        migration.load_export(path)


def test_load_export_without_names(tmp_path):
    path = tmp_path / "export.json"
    path.write_text(json.dumps([{"username": "x", "email": "x@firebim.test"}, {"username": "y", "name": None}]))
    assert [user.name for user in migration.load_export(path)] == [None, None]
