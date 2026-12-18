"""A read-only demonstration of the approval tier, so that third-party examples can exercise it end to end.

``demo:approved`` is the only approval-tier scope: an unapproved app cannot obtain it, an app approved for it can, and
so can the official web app. The route reads nothing and stores nothing.
"""

from fastapi import APIRouter, Depends

from app.auth.principal import Principal
from app.auth.scopes import DEMO_APPROVED, require_scopes
from app.schemas.demo import ApprovedDemo

router = APIRouter(prefix="/demo", tags=["demo"])


@router.get("/approved", response_model=ApprovedDemo)
async def approved_demo(principal: Principal = Depends(require_scopes(DEMO_APPROVED))) -> ApprovedDemo:
    """Answers only tokens with the approval-tier scope demo:approved; others get 403 INSUFFICIENT_SCOPE."""
    return ApprovedDemo(message=f"This token holds {DEMO_APPROVED}.", client_id=principal.client_id)
