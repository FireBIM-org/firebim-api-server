"""Uploaded IFC models and IDS files store and return their size; the backfill fills in older files."""

import importlib.util
import io
import sys
from pathlib import Path

from botocore.exceptions import ClientError, EndpointConnectionError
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
    """Sizes by key; a key in `errors` raises that S3 error code, any other unknown key is a 404."""

    def __init__(self, sizes: dict[str, int], errors: dict[str, str] | None = None):
        self.sizes = sizes
        self.errors = errors or {}
        self.calls: list[str] = []

    def head_object(self, *, Bucket: str, Key: str):  # noqa: N803 (boto3's argument names)
        self.calls.append(Key)
        if Key in self.errors:
            raise ClientError({"Error": {"Code": self.errors[Key]}}, "HeadObject")
        if Key not in self.sizes:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": self.sizes[Key]}


class DownS3:
    """Storage that cannot be reached."""

    def __init__(self):
        self.calls = 0

    def head_object(self, *, Bucket: str, Key: str):  # noqa: N803
        self.calls += 1
        raise EndpointConnectionError(endpoint_url="http://s3.invalid")


def add_old_files(session: Session, user: User):
    session.add(IfcModel(id="m1", filename="a.ifc", s3_key="models/m1/a.ifc", user_id=user.id))
    session.add(IfcModel(id="m2", filename="b.ifc", s3_key="models/m2/b.ifc", user_id=user.id))
    session.add(IfcModel(id="m3", filename="c.ifc", s3_key="models/m3/c.ifc", user_id=user.id, size_bytes=7))
    session.add(IdsFile(id="i1", filename="a.ids", s3_key="ids/i1/a.ids", user_id=user.id))
    session.commit()


def counts(run, table: str) -> tuple[int, int, int]:
    result = run.tables[table]
    return result.filled, result.missing, result.failed


def test_backfill_fills_null_sizes_and_reports_missing_objects(session: Session, test_user: User):
    add_old_files(session, test_user)
    s3 = FakeS3({"models/m1/a.ifc": 100, "models/m3/c.ifc": 999, "ids/i1/a.ids": 5})

    run = load_backfill().backfill(session, s3, "bucket")

    assert counts(run, "ifc_models") == (1, 1, 0)
    assert counts(run, "ids_files") == (1, 0, 0)
    # a missing object is reported, but the run is complete: a rerun cannot change it
    assert run.complete
    assert session.get(IfcModel, "m1").size_bytes == 100
    assert session.get(IfcModel, "m2").size_bytes is None
    # a stored size is left alone and not even looked up
    assert session.get(IfcModel, "m3").size_bytes == 7
    assert "models/m3/c.ifc" not in s3.calls
    assert session.get(IdsFile, "i1").size_bytes == 5


def test_backfill_counts_access_and_storage_errors_as_failed_not_missing(session: Session, test_user: User):
    add_old_files(session, test_user)
    s3 = FakeS3({"models/m1/a.ifc": 100}, errors={"models/m2/b.ifc": "AccessDenied", "ids/i1/a.ids": "503"})

    run = load_backfill().backfill(session, s3, "bucket")

    assert counts(run, "ifc_models") == (1, 0, 1)
    assert counts(run, "ids_files") == (0, 0, 1)
    assert not run.complete and not run.stopped_early
    assert session.get(IfcModel, "m1").size_bytes == 100
    assert session.get(IfcModel, "m2").size_bytes is None


def test_backfill_stops_and_is_incomplete_when_storage_is_unreachable(session: Session, test_user: User):
    add_old_files(session, test_user)
    s3 = DownS3()

    run = load_backfill().backfill(session, s3, "bucket", max_consecutive_failures=2)

    assert run.stopped_early and not run.complete
    assert s3.calls == 2
    assert counts(run, "ifc_models") == (0, 0, 2)
    assert counts(run, "ids_files") == (0, 0, 0)


def test_backfill_commits_each_batch(session: Session, test_user: User):
    add_old_files(session, test_user)
    s3 = FakeS3({"models/m1/a.ifc": 100, "models/m2/b.ifc": 200, "ids/i1/a.ids": 5})
    commits = []
    original_commit = session.commit
    session.commit = lambda: (commits.append(1), original_commit())  # type: ignore[method-assign]

    run = load_backfill().backfill(session, s3, "bucket", batch_size=1)

    assert counts(run, "ifc_models") == (2, 0, 0) and counts(run, "ids_files") == (1, 0, 0)
    assert len(commits) == 3  # one per non-empty batch
    session.expire_all()
    assert session.get(IfcModel, "m2").size_bytes == 200


def test_backfill_dry_run_stores_nothing(session: Session, test_user: User):
    add_old_files(session, test_user)

    run = load_backfill().backfill(session, FakeS3({"models/m1/a.ifc": 100}), "bucket", dry_run=True, batch_size=1)

    assert run.tables["ifc_models"].filled == 1
    session.expire_all()
    assert session.get(IfcModel, "m1").size_bytes is None


def test_main_exits_1_and_says_incomplete_when_sizes_could_not_be_read(monkeypatch, capsys):
    module = load_backfill()
    incomplete = module.BackfillRun(tables={"ifc_models": module.BackfillResult(filled=3, failed=1)})
    complete = module.BackfillRun(tables={"ifc_models": module.BackfillResult(filled=3, missing=1)})
    monkeypatch.setattr(sys, "argv", ["backfill_file_sizes.py"])

    monkeypatch.setattr(module, "backfill", lambda *args, **kwargs: incomplete)
    assert module.main() == 1
    assert "INCOMPLETE" in capsys.readouterr().out

    monkeypatch.setattr(module, "backfill", lambda *args, **kwargs: complete)
    assert module.main() == 0
    assert "Complete." in capsys.readouterr().out
