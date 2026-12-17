"""Move the users exported from Authentik to Keycloak (docs/auth-design.md, "Migration from Authentik", steps 2 to 5).

    uv run python scripts/migrate_authentik_users.py scripts/fixtures/authentik-export.example.json --dry-run
    uv run python scripts/migrate_authentik_users.py export.json

The export is a JSON list of ``{"username", "email", "is_active", "is_admin", "name", "authentik_sub"}`` (step 2);
``name`` (Authentik's full name) and ``authentik_sub`` (the subject Authentik put in tokens, as in
``users.authentik_sub``) are optional and may be null.

The script first plans every user, and writes nothing unless the whole plan is free of conflicts:

- The API's user is the row with the export's ``authentik_sub``, or without one the row with its username.
- The Keycloak account is the one that row is already linked to (``users.subject``, from an earlier run), else one
  whose username or address matches, reused only when it has the export's address, verified, and no other API user
  is linked to it; else a new one. Anything else is a conflict: a username or address that matches an account with
  another or unverified address, matches of different accounts, an API user linked to another account, two export
  rows on one account or one API user, and duplicates in the export.
- A conflict is settled in a resolutions file (``--resolutions``): a JSON object from export username to the Keycloak
  user id to link, or ``"skip"`` to leave that user out. The next run honours it.

Then, for each planned user, it

- creates the account through the admin API, enabled as in Authentik, without a password and with its address marked
  verified (the "Forgot password" mail proves it), or leaves a reused account as it is (step 3);
- sets the first and last name from ``name``, split at the last space as Keycloak splits a single name from an
  identity provider; one word is the first name only. A reused account gets them only if it has neither name yet;
- adds active admins to ADMIN_GROUP, which reaches the API in the ``groups`` claim, and has them set up a one-time code
  at their first sign-in (step 5); an inactive one gets no admin rights;
- sets ``users.subject`` of the API's user to the account's id (step 4; run the Alembic migration 7c1e4f2a9b10 first).

Running it again after a complete or partial run changes nothing that is already done. It prints a summary and the
users to email with the "Forgot password" instructions (step 7). ``--dry-run`` only reads: it prints the plan and
writes nothing. The summary lists the users left without a last name: Keycloak asks them for it at their first
sign-in (README, "Moving users from Authentik").

Needs the API's database settings (POSTGRES_*) and AUTH_SERVER_ADMIN_URL and AUTH_SERVER_TOKEN_URL. Run it with
AUTH_SERVER_ADMIN_CLIENT_ID/_SECRET of a temporary confidential client that has the realm-management role realm-admin
and the client scope kc-admin-api, not the API's own client: that one may not add anyone to ADMIN_GROUP
(keycloak/README.md). Exit status 0 on success, 1 when the plan has conflicts or a user could not be migrated.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlmodel import Session, select  # noqa: E402

from app.auth.authz_server_admin import AuthServerAdmin, AuthServerError, AuthServerNotFound  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.models.models import User  # noqa: E402


@dataclass
class ExportedUser:
    username: str
    email: str | None
    is_active: bool
    is_admin: bool
    name: str | None = None
    authentik_sub: str | None = None


@dataclass
class Summary:
    dry_run: bool
    created: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    names_set: list[str] = field(default_factory=list)
    no_last_name: list[str] = field(default_factory=list)
    admins_added: list[str] = field(default_factory=list)
    inactive_admins: list[str] = field(default_factory=list)
    subjects_set: list[str] = field(default_factory=list)
    subjects_already_set: list[str] = field(default_factory=list)
    no_local_user: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    to_email: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def load_export(path: Path) -> list[ExportedUser]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("The export must be a JSON list of users")
    users = []
    for item in data:
        username = str(item["username"]).strip()
        if not username:
            raise ValueError("Every exported user needs a username")
        name = item.get("name")
        if name is not None and not isinstance(name, str):
            raise ValueError(f"The name of {username} must be a string or null")
        authentik_sub = item.get("authentik_sub")
        if authentik_sub is not None and not isinstance(authentik_sub, str):
            raise ValueError(f"The authentik_sub of {username} must be a string or null")
        users.append(
            ExportedUser(
                username=username,
                email=(str(item["email"]).strip() or None) if item.get("email") else None,
                is_active=bool(item.get("is_active", True)),
                is_admin=bool(item.get("is_admin", False)),
                name=name,
                authentik_sub=authentik_sub.strip() or None if authentik_sub else None,
            )
        )
    return users


def load_resolutions(path: Path | None, users: list[ExportedUser]) -> dict[str, str]:
    """The operator's decisions: export username -> a Keycloak user id to link, or "skip"."""
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(v, str) and v.strip() for v in data.values()):
        raise ValueError('The resolutions file must map export usernames to a Keycloak user id or "skip"')
    unknown = sorted(set(data) - {user.username for user in users})
    if unknown:
        raise ValueError(f"The resolutions file names users the export does not have: {', '.join(unknown)}")
    return {username: value.strip() for username, value in data.items()}


def split_name(name: str | None) -> tuple[str | None, str | None]:
    """First and last name from one full name: split at the last space, as Keycloak splits a single ``name`` from an
    identity provider (BrokeredIdentityContext.setName), after trimming and collapsing whitespace."""
    words = (name or "").split()
    if not words:
        return None, None
    if len(words) == 1:
        return words[0], None
    return " ".join(words[:-1]), words[-1]


@dataclass
class Planned:
    user: ExportedUser
    # The API's user to link, if there is one.
    local: User | None
    # "create", "reuse", "skip" or "conflict".
    action: str
    # The reused Keycloak account (full representation).
    account: dict[str, Any] | None = None
    note: str = ""


async def _account(admin: AuthServerAdmin, user_id: str) -> dict[str, Any] | None:
    try:
        return await admin.get_user(user_id)
    except AuthServerNotFound:
        return None


def _local_user(db: Session, user: ExportedUser) -> User | None:
    if user.authentik_sub:
        return db.exec(select(User).where(User.authentik_sub == user.authentik_sub)).first()
    return db.exec(select(User).where(User.username == user.username)).first()


def _linked_elsewhere(db: Session, account_id: str, local: User | None) -> User | None:
    """Another API user already linked to ``account_id``."""
    owner = db.exec(select(User).where(User.subject == account_id)).first()
    return owner if owner is not None and (local is None or owner.id != local.id) else None


async def _target(
    admin: AuthServerAdmin, db: Session, user: ExportedUser, local: User | None, decision: str | None
) -> tuple[str | None, dict[str, Any] | None, str]:
    """``(conflict, account, note)``: the Keycloak account for ``user`` (None: create one), or why there is none."""
    if decision is not None:
        account = await _account(admin, decision)
        if account is None:
            return f"the resolutions file names Keycloak user {decision}, which does not exist", None, ""
        if local is not None and local.subject not in (None, decision):
            return f"users.subject is {local.subject}, not {decision} as the resolutions file says", None, ""
        owner = _linked_elsewhere(db, decision, local)
        if owner is not None:
            return f"Keycloak user {decision} is already linked to the API user {owner.username}", None, ""
        return None, account, "as the resolutions file says"

    matches: dict[str, dict[str, Any]] = {}
    by_username = await admin.find_user_by_username(user.username)
    by_email = await admin.find_user_by_email(user.email) if user.email else None
    for match in (by_username, by_email):
        if match is not None:
            matches[match["id"]] = match

    if local is not None and local.subject:
        others = sorted(set(matches) - {local.subject})
        if others:
            return (
                f"users.subject is {local.subject}, but the username or address match Keycloak user "
                f"{', '.join(others)}",
                None,
                "",
            )
        account = await _account(admin, local.subject)
        if account is None:
            return f"users.subject is {local.subject}, which is no Keycloak user", None, ""
        return None, account, "already linked"

    if not matches:
        return None, None, ""
    if len(matches) > 1:
        return f"the username and the address match different Keycloak users ({', '.join(sorted(matches))})", None, ""
    account_id = next(iter(matches))
    account = await _account(admin, account_id)
    if account is None:
        return f"Keycloak user {account_id} disappeared during the run", None, ""
    address = (account.get("email") or "").lower()
    if not user.email or address != user.email.lower():
        return f"Keycloak user {account_id} matches but has another address ({account.get('email')})", None, ""
    if not account.get("emailVerified"):
        return f"Keycloak user {account_id} has this address, but it is not verified", None, ""
    owner = _linked_elsewhere(db, account_id, local)
    if owner is not None:
        return f"Keycloak user {account_id} is already linked to the API user {owner.username}", None, ""
    return None, account, "same verified address"


async def plan_migration(
    users: list[ExportedUser], admin: AuthServerAdmin, db: Session, resolutions: dict[str, str] | None = None
) -> tuple[list[Planned], list[str]]:
    """The plan for every exported user and the conflicts; reads only."""
    resolutions = resolutions or {}
    conflicts: list[str] = []
    for label, values in (
        ("username", [user.username.lower() for user in users]),
        ("address", [user.email.lower() for user in users if user.email]),
        ("authentik_sub", [user.authentik_sub for user in users if user.authentik_sub]),
    ):
        for value, count in sorted(Counter(values).items()):
            if count > 1:
                conflicts.append(f"the export has the {label} {value} {count} times")

    plans: list[Planned] = []
    for user in users:
        local = _local_user(db, user)
        decision = resolutions.get(user.username)
        if decision == "skip":
            plans.append(Planned(user, local, "skip", note="skipped by the resolutions file"))
            continue
        conflict, account, note = await _target(admin, db, user, local, decision)
        if conflict:
            conflicts.append(f"{user.username}: {conflict}")
            plans.append(Planned(user, local, "conflict", note=conflict))
        else:
            plans.append(Planned(user, local, "reuse" if account else "create", account, note))

    by_account: dict[str, list[str]] = defaultdict(list)
    by_local: dict[str, list[str]] = defaultdict(list)
    for planned in plans:
        if planned.account is not None:
            by_account[planned.account["id"]].append(planned.user.username)
        if planned.local is not None and planned.action != "skip":
            by_local[planned.local.id].append(planned.user.username)
    for account_id, usernames in sorted(by_account.items()):
        if len(usernames) > 1:
            conflicts.append(f"{', '.join(usernames)} would all be linked to Keycloak user {account_id}")
    for _, usernames in sorted(by_local.items()):
        if len(usernames) > 1:
            conflicts.append(f"{', '.join(usernames)} are all the same API user")
    return plans, conflicts


def _names_after(
    account: dict[str, Any] | None, first: str | None, last: str | None
) -> tuple[str | None, str | None, bool]:
    """The names an account has after the migration, and whether they are the export's: a new account gets the
    export's, a reused one only if it has neither."""
    if account is None:
        return first, last, first is not None
    if account.get("firstName") or account.get("lastName") or not first:
        return account.get("firstName"), account.get("lastName"), False
    return first, last, True


async def migrate(
    users: list[ExportedUser],
    admin: AuthServerAdmin,
    db: Session,
    *,
    dry_run: bool,
    resolutions: dict[str, str] | None = None,
) -> Summary:
    summary = Summary(dry_run=dry_run)
    group = None
    if any(user.is_admin and user.is_active for user in users):
        group = await admin.find_group(settings.ADMIN_GROUP)
        if group is None:
            raise AuthServerError(f"The admin group {settings.ADMIN_GROUP!r} does not exist in Keycloak")
    plans, summary.conflicts = await plan_migration(users, admin, db, resolutions)
    if summary.conflicts:
        return summary  # nothing is written while any conflict is unresolved
    write = not dry_run
    for planned in plans:
        user = planned.user
        if planned.action == "skip":
            summary.skipped.append(user.username)
            continue
        try:
            first_name, last_name = split_name(user.name)
            first, last, named = _names_after(planned.account, first_name, last_name)
            if planned.action == "create":
                subject = None
                if write:
                    subject = await admin.create_user(
                        username=user.username,
                        email=user.email,
                        enabled=user.is_active,
                        first_name=first_name,
                        last_name=last_name,
                    )
                summary.created.append(user.username)
            else:
                subject = planned.account["id"]
                if named and write:
                    await admin.set_user_names(planned.account, first_name=first_name, last_name=last_name)
                summary.reused.append(user.username)
            if named:
                summary.names_set.append(
                    f"{user.username}: first name {first}" + (f", last name {last}" if last else "")
                )
            if not last:
                summary.no_last_name.append(user.username)

            if user.is_admin and not user.is_active:
                summary.inactive_admins.append(user.username)
            elif user.is_admin:
                if write:
                    await admin.add_user_to_group(subject, group["id"])
                    # The admin pages refuse an administrator without a one-time code: set it up at the first sign-in.
                    await admin.require_otp_setup(subject)
                summary.admins_added.append(user.username)

            local = planned.local
            if local is None:
                summary.no_local_user.append(user.username)
            elif local.subject is not None:
                summary.subjects_already_set.append(user.username)
            else:
                if write:
                    local.subject = subject
                    db.add(local)
                    db.commit()
                summary.subjects_set.append(user.username)

            if user.is_active and user.email:
                summary.to_email.append({"username": user.username, "email": user.email})
        except AuthServerError as exc:
            db.rollback()
            summary.errors.append(f"{user.username}: {exc}")
    return summary


def print_summary(summary: Summary) -> None:
    if summary.conflicts:
        print("Authentik to Keycloak user migration: nothing was written, the plan has conflicts")
        for conflict in summary.conflicts:
            print(f"  - {conflict}")
        print("Settle each one (fix the export or Keycloak, or name the user in --resolutions), then run again.")
        return
    mode = " (dry run: nothing was written)" if summary.dry_run else ""
    print(f"Authentik to Keycloak user migration{mode}")
    for label, names in (
        ("Created in Keycloak", summary.created),
        ("Already in Keycloak (reused)", summary.reused),
        ("Skipped (resolutions file)", summary.skipped),
        ("Names set", summary.names_set),
        ("Without a last name (asked for it at the first sign-in)", summary.no_last_name),
        (f"Added to {settings.ADMIN_GROUP}", summary.admins_added),
        ("Admins in Authentik but inactive (no admin rights)", summary.inactive_admins),
        ("users.subject set", summary.subjects_set),
        ("users.subject already set", summary.subjects_already_set),
        ("No API user (nothing to link)", summary.no_local_user),
        ("Errors", summary.errors),
    ):
        print(f"  {label}: {len(names)}")
        for name in names:
            print(f"    - {name}")
    print('\nEmail these users and ask them to choose "Forgot password" on the sign-in page:')
    for entry in summary.to_email:
        print(f"  {entry['username']} <{entry['email']}>")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Move users exported from Authentik to Keycloak.")
    parser.add_argument(
        "export", type=Path, help="JSON list of {username, email, is_active, is_admin, name, authentik_sub}"
    )
    parser.add_argument(
        "--resolutions", type=Path, help='JSON object: export username -> Keycloak user id to link, or "skip"'
    )
    parser.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)

    from app.auth.authz_server_admin import get_auth_server_admin
    from app.models import database

    users = load_export(args.export)
    resolutions = load_resolutions(args.resolutions, users)
    with Session(database.engine) as db:
        try:
            summary = asyncio.run(
                migrate(users, get_auth_server_admin(), db, dry_run=args.dry_run, resolutions=resolutions)
            )
        except AuthServerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(summary.as_dict(), indent=2))
    else:
        print_summary(summary)
    return 1 if summary.errors or summary.conflicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
