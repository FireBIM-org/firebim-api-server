"""Response models of the IDS file API (app/api/ids.py)."""

from datetime import datetime

from pydantic import BaseModel


class IdsFileSummary(BaseModel):
    """An IDS file's metadata (GET /ids-files and GET /ids-files/{id})."""

    id: str
    filename: str
    created_at: datetime
    # set on the first change after the upload
    updated_at: datetime | None = None
    # bytes of the uploaded file; null for files uploaded before sizes were stored
    size_bytes: int | None = None


class IdsFileUploadResponse(BaseModel):
    """POST /ids-files: the file is stored."""

    id: str
