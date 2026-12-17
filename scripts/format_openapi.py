#!/usr/bin/env python3
"""Write openapi.json in its canonical form, or check that it is in it (--check).

The canonical form is JSON with a 2-space indent, non-ASCII characters written as themselves and
a trailing newline. firebim-api-server writes its openapi.json with the same function, so a copy
of its spec is byte-identical to the original. Python, not JSON.stringify: JavaScript would write
1.0 as 1 and so produce a different file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def canonical(text: str) -> str:
    return json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, nargs="?", default=Path("openapi.json"))
    parser.add_argument("--check", action="store_true", help="fail if the file is not canonical")
    args = parser.parse_args()

    text = args.path.read_text(encoding="utf-8")
    formatted = canonical(text)
    if text == formatted:
        return 0
    if args.check:
        print(
            f"{args.path} is not in canonical form. Run `make format-openapi` and commit the result.",
            file=sys.stderr,
        )
        return 1
    args.path.write_text(formatted, encoding="utf-8")
    print(f"Formatted {args.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
