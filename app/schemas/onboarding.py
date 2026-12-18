from typing import Literal

from pydantic import BaseModel

OnboardingChange = Literal["member_added", "password_removed"]


class OnboardingRequest(BaseModel):
    # List the accounts and what would change, and change nothing.
    dry_run: bool = True


class OnboardedUser(BaseModel):
    # The authorization server's user id (the token subject).
    user_id: str
    email: str
    # What was changed (or, in a dry run, would be); empty when the account needed nothing.
    changes: list[OnboardingChange]
    emailed: bool
    # Why the account was left as it is, e.g. an unverified email address or an administrator's account.
    error: str | None = None


class OnboardingResult(BaseModel):
    organization_id: str
    organization_name: str
    dry_run: bool
    # The organization's domains that route to its identity provider; only accounts at these are moved.
    domains: list[str]
    users: list[OnboardedUser]
