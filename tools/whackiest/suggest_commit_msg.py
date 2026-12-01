#!/usr/bin/env python3
"""prepare-commit-msg hook: suggest a wHACKiest commit message."""

from __future__ import annotations

import re
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO))

from tools.whackiest.classify_staged import classify_staged, format_suggestion_block
from tools.whackiest.prefixes import PREFIXES

SKIP_SOURCES = frozenset({"merge", "squash", "commit", "template"})
_MSG_RE = re.compile(r"^(" + "|".join(PREFIXES) + r"):\s+.{3,}")


def _first_subject(text: str) -> str | None:
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        return line
    return None


def main() -> int:
    if len(sys.argv) < 2:
        return 0

    commit_msg_file = Path(sys.argv[1])
    source = sys.argv[2] if len(sys.argv) > 2 else ""

    if source in SKIP_SOURCES:
        return 0

    existing = (
        commit_msg_file.read_text(encoding="utf-8", errors="replace")
        if commit_msg_file.exists()
        else ""
    )
    body_lines = [
        line
        for line in existing.splitlines()
        if not line.startswith("# wHACKiest") and not line.startswith("#   ")
        and line not in ("#", "# Staged paths:", "# Edit the message below (remove these # lines). Format: <prefix>: <description>")
        and not line.startswith("#   - ")
        and not line.startswith("#   …")
    ]
    body = "\n".join(body_lines).strip()

    subject = _first_subject(body)
    if subject and _MSG_RE.match(subject):
        return 0

    result = classify_staged()
    if not result.paths and not body:
        return 0

    suggestion = format_suggestion_block(result)
    if body:
        new_content = suggestion + body + "\n"
    else:
        new_content = suggestion + result.message + "\n"
    commit_msg_file.write_text(new_content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())