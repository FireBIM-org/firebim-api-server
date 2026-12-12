import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from sqlmodel import Session, select

from app.auth.activity import record_user_activity
from app.core.config import settings
from app.models.database import get_db
from app.models.models import User

# Bearer token extraction
security = HTTPBearer()

# Cached JWKS client for verifying Authentik-signed tokens
_jwks_client = None


def get_jwks_client() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        # Use the internal URL (reachable inside Docker) if set, otherwise the public issuer URL
        base_url = settings.AUTHENTIK_INTERNAL_URL or settings.AUTHENTIK_ISSUER_URL
        jwks_url = f"{base_url.rstrip('/')}/jwks/"
        _jwks_client = PyJWKClient(jwks_url)
    return _jwks_client


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    """Validate an Authentik-issued JWT and return the local user (auto-provisioned)."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    token = credentials.credentials

    try:
        jwks_client = get_jwks_client()
        signing_key = jwks_client.get_signing_key_from_jwt(token)

        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256", "ES256"],
            issuer=settings.AUTHENTIK_ISSUER_URL,
            options={"verify_aud": False},
        )

        sub: str = payload.get("sub")
        if sub is None:
            raise credentials_exception
    except jwt.PyJWTError:
        raise credentials_exception from None

    # The verified claims (e.g. ``groups``) for app.auth.admin; the return type stays a plain User.
    request.state.token_claims = payload

    # Find or auto-provision user based on Authentik subject
    user = db.exec(select(User).where(User.authentik_sub == sub)).first()

    if user is None:
        email = payload.get("email", "")
        username = payload.get("preferred_username", sub)

        user = User(
            authentik_sub=sub,
            username=username,
            email=email,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        # Keep local profile in sync with Authentik claims
        updated = False
        email = payload.get("email")
        username = payload.get("preferred_username")

        if email and user.email != email:
            user.email = email
            updated = True
        if username and user.username != username:
            user.username = username
            updated = True
        if updated:
            db.commit()
            db.refresh(user)

    # Return the connection to the pool now. A session holds its connection from
    # the first query until it closes, and most authenticated routes (lexicon,
    # ontologies, rulebuilder) never use the database, so keeping it would tie up
    # a pooled connection for the whole request. Closing detaches `user` with its
    # columns loaded; a route that uses the same session gets a fresh connection
    # when it next queries.
    db.close()
    # A deactivated user is refused by get_current_active_user; their token must not keep moving last_seen_at.
    if user.is_active:
        await record_user_activity(user.id)
    return user


async def get_current_active_user(current_user: User = Depends(get_current_user)):
    """Check if the current user is active."""
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user
