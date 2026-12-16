"""Company onboarding: move the accounts that exist at an organization's domains to the company's own sign-in.

Keycloak routes an address to the company's identity provider only for accounts without a password; one that
registered with a password before the company was onboarded keeps signing in with it. For every account at a domain
of the organization that routes to an identity provider, onboarding therefore

1. makes it an unmanaged member of the organization, so deleting the organization later keeps the account;
2. removes its password, so the next sign-in goes to the company's identity provider, whose first-login flow
   ("firebim company first login" in keycloak/realm.yaml) links it to the same account and its FireBIM data;
3. tells the user by email (when SMTP is configured; otherwise the result lists whom to tell).

Only accounts with a verified email address are moved. Administrators' accounts are out of the API's reach in the
authorization server and are reported, not changed. ``dry_run`` (the default) changes nothing.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from app.auth import app_registry as registry
from app.auth.admin import require_admin
from app.auth.authz_server_admin import AuthServerAdmin, AuthServerError, get_auth_server_admin
from app.core.errors import ApiError
from app.core.mail import mail_configured, send_mail
from app.schemas.onboarding import OnboardedUser, OnboardingRequest, OnboardingResult

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/organizations", tags=["admin"], dependencies=[Depends(require_admin)])

MAIL_SUBJECT = "You now sign in to FireBIM through {organization}"
MAIL_BODY = """Hello,

{organization} has connected its own sign-in to FireBIM. From now on you sign in to FireBIM with your {organization}
account: enter {email} on the FireBIM sign-in page and you will be taken to {organization}'s sign-in.

Your FireBIM password has been removed. Your data in FireBIM is unchanged.

If you did not expect this, contact your administrator.
"""


async def _onboard_user(
    admin: AuthServerAdmin, organization: dict[str, Any], user: dict[str, Any], *, dry_run: bool
) -> OnboardedUser:
    entry = OnboardedUser(user_id=user["id"], email=user["email"], changes=[], emailed=False)
    if not user.get("emailVerified"):
        entry.error = "The email address is not verified, so the account may not belong to its owner"
        return entry
    if not (user.get("access") or {}).get("manage", False):
        entry.error = "An administrator's account; move it by hand in the authorization server"
        return entry
    is_member = await registry.call(admin.is_organization_member(organization["id"], user["id"]))
    passwords = [c for c in await registry.call(admin.user_credentials(user["id"])) if c.get("type") == "password"]
    if not is_member:
        entry.changes.append("member_added")
    if passwords:
        entry.changes.append("password_removed")
    if dry_run or not entry.changes:
        return entry
    try:
        # Membership first: an account must never be left without a password and outside the organization.
        if not is_member:
            await admin.add_organization_member(organization["id"], user["id"])
        for credential in passwords:
            await admin.delete_credential(user["id"], credential["id"])
    except AuthServerError as exc:
        logger.warning("Onboarding %s into %s failed: %s", user["id"], organization["id"], exc)
        entry.error = "The authorization server refused the change"
        return entry
    if mail_configured():
        name = organization.get("name") or organization["id"]
        try:
            await run_in_threadpool(
                send_mail,
                user["email"],
                MAIL_SUBJECT.format(organization=name),
                MAIL_BODY.format(organization=name, email=user["email"]),
            )
            entry.emailed = True
        except Exception:
            logger.warning("Could not email %s about the onboarding", user["id"], exc_info=True)
    return entry


@router.post("/{org_id}/onboarding", response_model=OnboardingResult)
async def onboard_existing_users(
    org_id: str, payload: OnboardingRequest, admin: AuthServerAdmin = Depends(get_auth_server_admin)
) -> OnboardingResult:
    """Move the existing accounts at the organization's domains to its identity provider (see the module notes)."""
    organization = await registry.call(admin.get_organization(org_id))
    if organization is None:
        raise ApiError(404, "Organization not found", "NOT_FOUND")
    domains = sorted(
        domain["name"].lower()
        for domain in organization.get("domains") or []
        if domain.get("identityProviderAlias") and domain.get("verified")
    )
    if not domains:
        raise ApiError(
            409,
            "No verified domain of this organization routes to an identity provider; its users would be locked out",
            "NO_ROUTED_DOMAIN",
        )
    users = []
    for domain in domains:
        for user in await registry.call(admin.users_at_domain(domain)):
            users.append(await _onboard_user(admin, organization, user, dry_run=payload.dry_run))
    return OnboardingResult(
        organization_id=org_id,
        organization_name=organization.get("name") or org_id,
        dry_run=payload.dry_run,
        domains=domains,
        users=users,
    )
