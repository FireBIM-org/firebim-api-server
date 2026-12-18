"""A user who signed in through a company's identity provider must have signed in there within
COMPANY_SIGN_IN_MAX_AGE_SECONDS, whatever client the token was issued to.

Such a user keeps Keycloak's session (30 days idle) and any offline tokens (up to 60 days) after the company has
removed them. So every access token carries the alias of the identity provider the session was signed in with (claim
``idp``, from Keycloak's built-in client scope ``basic``, set up by keycloak/provision.py) next to ``auth_time``, and a
token whose sign-in through a company's provider is older than the limit is refused with 401 and an RFC 9470
challenge (``insufficient_user_authentication`` with ``max_age``). The client then authorizes again with ``max_age``
(the web app also with the user's address as ``login_hint``): that passes through the company's provider without a
page while the user is still signed in there, and fails once the company has removed them. A refresh keeps
``auth_time`` and does not help.

Every provider not listed in SOCIAL_IDENTITY_PROVIDERS counts as a company's, so an unknown one gets the rule. A token
with ``idp`` but no usable ``auth_time`` is refused too. Service accounts (client credentials, no user session) and
password or social sign-ins are not affected.
"""

from __future__ import annotations

import time
from typing import Any

from app.core.config import settings
from app.core.errors import ApiError

REAUTH_REQUIRED = "REAUTH_REQUIRED"


def sign_in_age_denial(claims: dict[str, Any], token_scheme: str, *, now: float | None = None) -> ApiError | None:
    """The refusal for verified token ``claims`` whose company sign-in is too old, or None."""
    limit = settings.COMPANY_SIGN_IN_MAX_AGE_SECONDS
    if not limit:
        return None
    provider = claims.get("idp")
    if not provider or provider in settings.social_identity_providers:
        return None
    auth_time = claims.get("auth_time")
    current = time.time() if now is None else now
    if isinstance(auth_time, int | float) and not isinstance(auth_time, bool) and current - auth_time <= limit:
        return None
    return ApiError(
        401,
        f"Sign in through your company again: FireBIM accepts a company sign-in for {limit} seconds",
        REAUTH_REQUIRED,
        headers={
            "WWW-Authenticate": (
                f'{token_scheme} error="insufficient_user_authentication", '
                f'error_description="A more recent sign-in through your company is required", max_age="{limit}"'
            )
        },
        extra={"max_age": limit},
    )


__all__ = ["REAUTH_REQUIRED", "sign_in_age_denial"]
