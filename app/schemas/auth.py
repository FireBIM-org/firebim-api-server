from sqlmodel import SQLModel


class UserBase(SQLModel):
    username: str
    # As the authorization server reports it. Not EmailStr: that refuses reserved domains such as the .test addresses
    # of the local test accounts, and organization service accounts have no address ("").
    email: str


class User(UserBase):
    id: str
    is_active: bool
    # In ADMIN_GROUP (the token's groups claim); decides what the web app shows, grants nothing by itself.
    is_admin: bool
    # This access token passes the admin checks: admin role, the admin scope and, if configured, the required acr
    # (app/auth/admin.py). False for an admin whose token lacks the scope or the step-up.
    admin_session: bool
    # The scopes granted to this access token.
    scopes: list[str]

    class Config:
        orm_mode = True
