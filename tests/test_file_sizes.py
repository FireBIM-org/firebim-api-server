"""Uploaded IFC models and IDS files store and return their size; the backfill fills in older files."""

import importlib.util
import io
import sys
from pathlib import Path

from botocore.exceptions import ClientError
from sqlmodel import Session

from app.models.models import IdsFile, IfcModel, User

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "backfill_file_sizes.py"


def load_backfill():
    spec = importlib.util.spec_from_file_location("backfill_file_sizes", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    # registered first: the script's dataclass looks its module up in sys.modules
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_model_upload_stores_and_returns_its_size(client, mock_s3, mock_celery):
    content = b"ISO-10303-21; 20 bytes"
    response = client.post("/ifc-models", files={"file": ("m.ifc", io.BytesIO(content))})
    assert response.status_code == 201
    model_id = response.json()["id"]

    assert client.get(f"/ifc-models/{model_id}").json()["size_bytes"] == len(content)
    assert [m["size_bytes"] for m in client.get("/ifc-models").json()] == [len(content)]


def test_ids_upload_stores_and_returns_its_size(client, mock_s3):
    content = b"<ids>test</ids>"
    response = client.post("/ids-files", files={"file": ("t.ids", io.BytesIO(content))})
    assert response.status_code == 201
    ids_id = response.json()["id"]

    assert client.get(f"/ids-files/{ids_id}").json()["size_bytes"] == len(content)
    assert [f["size_bytes"] for f in client.get("/ids-files").json()] == [len(content)]


def test_files_without_a_stored_size_return_null(client, session: Session, test_user: User):
    session.add(IfcModel(id="old", filename="old.ifc", s3_key="models/old/old.ifc", user_id=test_user.id))
    session.commit()

    assert client.get("/ifc-models/old").json()["size_bytes"] is None


class FakeS3:
    def __init__(self, sizes: dict[str, int]):
        self.sizes = sizes

    def head_object(self, *, Bucket: str, Key: str):  # noqa: N803 (boto3's argument names)
        if Key not in self.sizes:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": self.sizes[Key]}


def add_old_files(session: Session, user: User):
    session.add(IfcModel(id="m1", filename="a.ifc", s3_key="models/m1/a.ifc", user_id=user.id))
    session.add(IfcModel(id="m2", filename="b.ifc", s3_key="models/m2/b.ifc", user_id=user.id))
    session.add(IfcModel(id="m3", filename="c.ifc", s3_key="models/m3/c.ifc", user_id=user.id, size_bytes=7))
    session.add(IdsFile(id="i1", filename="a.ids", s3_key="ids/i1/a.ids", user_id=user.id))
    session.commit()


def test_backfill_fills_null_sizes_and_reports_missing_objects(session: Session, test_user: User):
    add_old_files(session, test_user)
    s3 = FakeS3({"models/m1/a.ifc": 100, "models/m3/c.ifc": 999, "ids/i1/a.ids": 5})

    results = load_backfill().backfill(session, s3, "bucket")

    assert (results["ifc_models"].filled, results["ifc_models"].missing) == (1, 1)
    assert (results["ids_files"].filled, results["ids_files"].missing) == (1, 0)
    assert session.get(IfcModel, "m1").size_bytes == 100
    assert session.get(IfcModel, "m2").size_bytes is None
    # a stored size is left alone
    assert session.get(IfcModel, "m3").size_bytes == 7
    assert session.get(IdsFile, "i1").size_bytes == 5


def test_backfill_dry_run_stores_nothing(session: Session, test_user: User):
    add_old_files(session, test_user)

    results = load_backfill().backfill(session, FakeS3({"models/m1/a.ifc": 100}), "bucket", dry_run=True)

    assert results["ifc_models"].filled == 1
    session.expire_all()
    assert session.get(IfcModel, "m1").size_bytes is None
