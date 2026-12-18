from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class IfcEntityCreate(BaseModel):
    id: str
    type: str
    global_id: str = Field(alias="globalId")
    name: str | None = None
    attributes: dict[str, Any] = {}
    parent_id: str | None = Field(default=None, alias="parentId")

    class Config:
        populate_by_name = True


class IfcPropertyCreate(BaseModel):
    entity_id: str
    property_set_name: str
    property_name: str
    value: str
    value_type: str


class IfcQuantityCreate(BaseModel):
    entity_id: str
    quantity_set_name: str
    quantity_name: str
    value: str
    value_type: str


class IfcSqlDataUpload(BaseModel):
    entities: list[IfcEntityCreate] = []
    properties: list[IfcPropertyCreate] = []
    quantities: list[IfcQuantityCreate] = []


class IfcModelSummary(BaseModel):
    """An IFC model in the current user's list (GET /ifc-models)."""

    id: str
    filename: str
    created_at: datetime
    # set on the first change after the upload
    updated_at: datetime | None = None
    # pending, processing, processed or failed
    status: str
    # bytes of the uploaded file; null for files uploaded before sizes were stored
    size_bytes: int | None = None


class IfcModelDetail(IfcModelSummary):
    """One IFC model's metadata (GET /ifc-models/{id})."""

    # the Celery task processing the model; unset until it is queued
    task_id: str | None = None


class IfcModelUploadResponse(BaseModel):
    """POST /ifc-models: the model is stored and queued for processing."""

    id: str
    task_id: str | None = None
    status: str


class IfcDataPayloadResponse(BaseModel):
    """POST /ifc-models/{id}/data-payload: what was stored."""

    message: str
    entity_count: int
    property_count: int
    quantity_count: int
