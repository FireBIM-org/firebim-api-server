"""Fill in size_bytes for IFC models and IDS files uploaded before the API stored sizes.

The API records a file's size when it is uploaded. Files uploaded earlier have a null size_bytes;
this script reads each one's size from object storage (a HEAD request per file) and stores it.
Run it once per environment after migration 5b7e1c9d2a34, with the API's database and S3
settings in the environment:

    uv run python scripts/backfill_file_sizes.py --dry-run
    uv run python scripts/backfill_file_sizes.py

It only fills null sizes, so running it again is safe. A file whose object is missing from
storage keeps a null size and is reported.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

ROOT_DIR = Path(__file__).resolve().parent.parent

logger = logging.getLogger("backfill_file_sizes")


@dataclass
class BackfillResult:
    filled: int = 0
    missing: int = 0


def object_size(s3, bucket: str, key: str) -> int | None:
    """The object's size in bytes, or None when it can't be read."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except (ClientError, BotoCoreError) as exc:
        logger.warning("Could not read the size of %s: %s", key, exc)
        return None
    size = head.get("ContentLength")
    return size if isinstance(size, int) and size >= 0 else None


def backfill(session, s3, bucket: str, *, dry_run: bool = False) -> dict[str, BackfillResult]:
    """Store the size of every IFC model and IDS file whose size_bytes is null."""
    from sqlmodel import select

    from app.models.models import IdsFile, IfcModel

    results: dict[str, BackfillResult] = {}
    for table in (IfcModel, IdsFile):
        result = BackfillResult()
        for row in session.exec(select(table).where(table.size_bytes.is_(None))).all():
            size = object_size(s3, bucket, row.s3_key)
            if size is None:
                result.missing += 1
                continue
            row.size_bytes = size
            session.add(row)
            result.filled += 1
        results[table.__tablename__] = result
    if dry_run:
        session.rollback()
    else:
        session.commit()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report what would be filled, store nothing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    sys.path.insert(0, str(ROOT_DIR))
    from sqlmodel import Session

    from app.core.s3 import BUCKET_NAME, s3_client
    from app.models.database import engine

    with Session(engine) as session:
        results = backfill(session, s3_client, BUCKET_NAME, dry_run=args.dry_run)
    verb = "would fill" if args.dry_run else "filled"
    for table, result in results.items():
        print(f"{table}: {verb} {result.filled}, object missing or unreadable for {result.missing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
