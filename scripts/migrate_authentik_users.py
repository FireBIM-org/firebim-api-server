"""Move the users exported from Authentik to Keycloak (design "Migration from Authentik", steps 2 to 5).

    uv run python scripts/migrate_authentik_users.py scripts/fixtures/authentik-export.example.json --dry-run
    uv run python scripts/migrate_authentik_users.py export.json

The export is a JSON list of ``{"username", "email", "is_active", "is_admin"}`` (step 2). For each user the script

- creates the user in Keycloak through the admin API, enabled as in Authentik and without a password, or reuses the
  Keycloak user that already has this username (or email), so running it again changes nothing (step 3);
- adds admins to ADMIN_GROUP, which reaches the API in the ``groups`` claim, and has them set up a one-time code at
  their first sign-in (step 5);
- sets ``users.subject`` of the API's user with the same username to the Keycloak user id (step 4; run the Alembic
  migration 7c1e4f2a9b10 first). A local user whose subject is already set to another id is reported, not changed.

It prints a summary and the users to email with the "Forgot password" instructions (step 7). ``--dry-run`` only
reads: it reports what it would create, link and add, and writes nothing.

Needs the API's database settings (POSTGRES_*) and AUTH_SERVER_ADMIN_URL and AUTH_SERVER_TOKEN_URL. Run it with
AUTH_SERVER_ADMIN_CLIENT_ID/_SECRET of a temporary confidential client that has the realm-management role realm-admin
and the client scope kc-admin-api, not the API's own client: that one may not add anyone to ADMIN_GROUP
(keycloak/README.md). Exit status 0 on success, 1 when a user could not be migrated.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlmodel import Session, select  # noqa: E402

from app.auth.authz_server_admin import AuthServerAdmin, AuthServerConflict, AuthServerError  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.models.models import User  # noqa: E402


@dataclass
class ExportedUser:
    username: str
    email: str | None
    is_active: bool
    is_admin: bool


@dataclass
class Summary:
    dry_run: bool
    created: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    admins_added: list[str] = field(default_factory=list)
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
        users.append(
            ExportedUser(
                username=username,
                email=(str(item["email"]).strip() or None) if item.get("email") else None,
                is_active=bool(item.get("is_active", True)),
                is_admin=bool(item.get("is_admin", False)),
            )
        )
    return users


async def _keycloak_user(admin: AuthServerAdmin, user: ExportedUser) -> dict[str, Any] | None:
    found = await admin.find_user_by_username(user.username)
    if found is None and user.email:
        # Realms that use the email address as username store the email as the username.
        found = await admin.find_user_by_email(user.email)
    return found


async def migrate(users: list[ExportedUser], admin: AuthServerAdmin, db: Session, *, dry_run: bool) -> Summary:
    summary = Summary(dry_run=dry_run)
    group = None
    if any(user.is_admin for user in users):
        group = await admin.find_group(settings.ADMIN_GROUP)
        if group is None:
            raise AuthServerError(f"The admin group {settings.ADMIN_GROUP!r} does not exist in Keycloak")
    for user in users:
        try:
            existing = await _keycloak_user(admin, user)
            if existing is not None:
                subject = existing["id"]
                summary.reused.append(user.username)
            elif dry_run:
                subject = None
                summary.created.append(user.username)
            else:
                try:
                    subject = await admin.create_user(username=user.username, email=user.email, enabled=user.is_active)
                except AuthServerConflict:
                    # Created meanwhile, or the email belongs to another Keycloak user.
                    existing = await _keycloak_user(admin, user)
                    if existing is None:
                        raise
                    subject = existing["id"]
                    summary.reused.append(user.username)
                else:
                    summary.created.append(user.username)

            if user.is_admin:
                if not dry_run:
                    await admin.add_user_to_group(subject, group["id"])
                    # The admin pages refuse an administrator without a one-time code: set it up at the first sign-in.
                    await admin.require_otp_setup(subject)
                summary.admins_added.append(user.username)

            local = db.exec(select(User).where(User.username == user.username)).first()
            if local is None:
                summary.no_local_user.append(user.username)
            elif subject is not None and local.subject == subject:
                summary.subjects_already_set.append(user.username)
            elif local.subject is not None:
                summary.conflicts.append(f"{user.username}: users.subject is already {local.subject}")
            else:
                if not dry_run:
                    owner = db.exec(select(User).where(User.subject == subject)).first()
                    if owner is not None:
                        summary.conflicts.append(f"{user.username}: subject {subject} belongs to {owner.username}")
                        continue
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
    mode = " (dry run: nothing was written)" if summary.dry_run else ""
    print(f"Authentik to Keycloak user migration{mode}")
    for label, names in (
        ("Created in Keycloak", summary.created),
        ("Already in Keycloak (reused)", summary.reused),
        (f"Added to {settings.ADMIN_GROUP}", summary.admins_added),
        ("users.subject set", summary.subjects_set),
        ("users.subject already set", summary.subjects_already_set),
        ("No API user with this username (nothing to link)", summary.no_local_user),
        ("Conflicts (not changed)", summary.conflicts),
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
    parser.add_argument("export", type=Path, help="JSON list of {username, email, is_active, is_admin}")
    parser.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)

    from app.auth.authz_server_admin import get_auth_server_admin
    from app.models import database

    users = load_export(args.export)
    with Session(database.engine) as db:
        try:
            summary = asyncio.run(migrate(users, get_auth_server_admin(), db, dry_run=args.dry_run))
        except AuthServerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(summary.as_dict(), indent=2))
    else:
        print_summary(summary)
    return 1 if summary.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
