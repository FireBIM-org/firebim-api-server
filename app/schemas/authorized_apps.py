from datetime import datetime

from pydantic import BaseModel


class GrantedScope(BaseModel):
    name: str
    # In words for the user, as on the consent screen.
    description: str


class AuthorizedApp(BaseModel):
    client_id: str
    name: str
    # Not reviewed by FireBIM (the consent screen showed the "unverified" warning).
    unverified: bool
    # The scopes the user agreed to that mean something to a person (not audience or technical scopes).
    scopes: list[GrantedScope]
    granted_at: datetime
