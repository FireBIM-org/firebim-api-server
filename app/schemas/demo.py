from pydantic import BaseModel


class ApprovedDemo(BaseModel):
    message: str
    # The client the access token was issued to.
    client_id: str | None
