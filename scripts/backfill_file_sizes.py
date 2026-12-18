"""Fill in size_bytes for IFC models and IDS files uploaded before the API stored sizes.

The API records a file's size when it is uploaded. Files uploaded earlier have a null size_bytes;
this script reads each one's size from object storage (a HEAD request per file) and stores it.
Run it once per environment after migration 5b7e1c9d2a34, with the API's database and S3
settings in the environment:

    uv run python scripts/backfill_file_sizes.py --dry-run
    uv run python scripts/backfill_file_sizes.py

Rows are read and committed in batches (--batch-size), so a run that stops part-way keeps what
it stored. It only fills null sizes, so running it again is safe and picks up where it stopped.

Each file ends up in one of three counts:
- filled: the size was read and stored;
- missing: storage says the object does not exist (404); the size stays null;
- failed: the size could not be read for another reason (access denied, a storage or network
  error); the size stays null and a later run tries again.

The run is incomplete when any file failed or the run stopped early: it stops after
--max-consecutive-failures failures in a row, which points at a configuration or storage problem
rather than at single files. An incomplete run says so and exits with status 1.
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

# Error codes S3-compatible stores use for a key that does not exist.
MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})


@dataclass
class BackfillResult:
    filled: int = 0
    missing: int = 0
    failed: int = 0


@dataclass
class BackfillRun:
    tables: dict[str, BackfillResult]
    stopped_early: bool = False

    @property
    def complete(self) -> bool:
        return not self.stopped_early and all(result.failed == 0 for result in self.tables.values())


class ObjectMissing(Exception):
    """Storage reports that the object does not exist."""


def object_size(s3, bucket: str, key: str) -> int:
    """The object's size in bytes.

    Raises ObjectMissing when storage reports the key does not exist. Any other storage or network
    error (ClientError, BotoCoreError) is raised as it is, and so is a response without a usable size
    (ValueError)."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if str(exc.response.get("Error", {}).get("Code")) in MISSING_CODES:
            raise ObjectMissing(key) from exc
        raise
    size = head.get("ContentLength")
    if not isinstance(size, int) or size < 0:
        raise ValueError(f"no usable ContentLength for {key}: {size!r}")
    return size


def backfill(
    session,
    s3,
    bucket: str,
    *,
    dry_run: bool = False,
    batch_size: int = 500,
    max_consecutive_failures: int = 20,
) -> BackfillRun:
    """Store the size of every IFC model and IDS file whose size_bytes is null, one batch at a time."""
    from sqlmodel import select

    from app.models.models import IdsFile, IfcModel

    tables = (IfcModel, IdsFile)
    run = BackfillRun(tables={table.__tablename__: BackfillResult() for table in tables})
    consecutive_failures = 0
    for table in tables:
        result = run.tables[table.__tablename__]
        last_id: str | None = None
        while not run.stopped_early:
            query = select(table).where(table.size_bytes.is_(None))
            if last_id is not None:
                query = query.where(table.id > last_id)
            rows = session.exec(query.order_by(table.id).limit(batch_size)).all()
            if not rows:
                break
            for row in rows:
                last_id = row.id
                try:
                    size = object_size(s3, bucket, row.s3_key)
                except ObjectMissing:
                    logger.warning("%s %s: object %s does not exist", table.__tablename__, row.id, row.s3_key)
                    result.missing += 1
                    consecutive_failures = 0
                    continue
                except (ClientError, BotoCoreError, ValueError) as exc:
                    logger.error(
                        "%s %s: could not read the size of %s: %s", table.__tablename__, row.id, row.s3_key, exc
                    )
                    result.failed += 1
                    consecutive_failures += 1
                    if consecutive_failures >= max_consecutive_failures:
                        logger.error(
                            "Stopping after %d failures in a row: check the S3 settings and the storage service",
                            consecutive_failures,
                        )
                        run.stopped_early = True
                        break
                    continue
                consecutive_failures = 0
                row.size_bytes = size
                session.add(row)
                result.filled += 1
            if dry_run:
                session.rollback()
            else:
                session.commit()
        if run.stopped_early:
            break
    return run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report what would be filled, store nothing")
    parser.add_argument("--batch-size", type=int, default=500, help="rows read and committed at a time (500)")
    parser.add_argument(
        "--max-consecutive-failures",
        type=int,
        default=20,
        help="stop after this many failures in a row (20)",
    )
    args = parser.parse_args()
    if args.batch_size < 1 or args.max_consecutive_failures < 1:
        parser.error("--batch-size and --max-consecutive-failures must be at least 1")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    sys.path.insert(0, str(ROOT_DIR))
    from sqlmodel import Session

    from app.core.s3 import BUCKET_NAME, s3_client
    from app.models.database import engine

    with Session(engine) as session:
        run = backfill(
            session,
            s3_client,
            BUCKET_NAME,
            dry_run=args.dry_run,
            batch_size=args.batch_size,
            max_consecutive_failures=args.max_consecutive_failures,
        )
    verb = "would fill" if args.dry_run else "filled"
    for table, result in run.tables.items():
        print(f"{table}: {verb} {result.filled}, object missing {result.missing}, failed {result.failed}")
    if run.complete:
        print("Complete.")
        return 0
    reason = "stopped after repeated failures" if run.stopped_early else "some sizes could not be read"
    print(f"INCOMPLETE: {reason}. Fix the cause and run the script again; it only fills sizes that are still null.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
