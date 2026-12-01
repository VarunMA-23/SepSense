#!/usr/bin/env python3
"""Validate commit messages on a PR branch (used in GitHub Actions)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO))

from tools.whackiest.prefixes import PREFIXES, commit_subject_regex

_MSG_RE = commit_subject_regex()
_MERGE_RE = re.compile(r"^Merge ", re.I)
_REVERT_RE = re.compile(r"^Revert ", re.I)


def _commits(base: str) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--format=%s", f"{base}..HEAD"],
        capture_output=True,
        text=True,
        check=True,
        cwd=_REPO,
    )
    return [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    try:
        subjects = _commits(base)
    except subprocess.CalledProcessError as exc:
        print(exc.stderr or exc, file=sys.stderr)
        return 1

    bad: list[str] = []
    for subject in subjects:
        if _MERGE_RE.match(subject) or _REVERT_RE.match(subject):
            continue
        if not _MSG_RE.match(subject):
            bad.append(subject)

    if bad:
        print("wHACKiest: the following commits do not match '<prefix>: <description>':", file=sys.stderr)
        for s in bad:
            print(f"  - {s}", file=sys.stderr)
        print("Example: scribble: testing actions", file=sys.stderr)
        print("Prefixes:", ", ".join(PREFIXES), file=sys.stderr)
        return 1

    print(f"wHACKiest: {len(subjects)} commit(s) validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())