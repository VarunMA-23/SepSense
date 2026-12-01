#!/usr/bin/env python3
"""commit-msg hook: enforce wHACKiest commit message format."""

from __future__ import annotations

import re
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO))

from tools.whackiest.prefixes import PREFIXES, PREFIX_PURPOSE

_MSG_RE = re.compile(r"^(" + "|".join(PREFIXES) + r"):\s+.{3,}")
_MERGE_RE = re.compile(r"^Merge (branch|remote-tracking|pull request)", re.I)
_REVERT_RE = re.compile(r"^Revert ", re.I)


def main() -> int:
    if len(sys.argv) < 2:
        print("validate_commit_message: missing commit message file", file=sys.stderr)
        return 1

    path = Path(sys.argv[1])
    text = path.read_text(encoding="utf-8", errors="replace")
    subject = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        subject = line
        break

    if not subject:
        print("wHACKiest: commit message is empty.", file=sys.stderr)
        return 1

    if _MERGE_RE.match(subject) or _REVERT_RE.match(subject):
        return 0

    if _MSG_RE.match(subject):
        return 0

    print("wHACKiest: commit message must match '<prefix>: <description>'", file=sys.stderr)
    print(f"  Got: {subject!r}", file=sys.stderr)
    print("  Allowed prefixes:", ", ".join(f"{p} ({PREFIX_PURPOSE[p]})" for p in PREFIXES), file=sys.stderr)
    print("  Example: brainwave: implement prediction pipeline", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())