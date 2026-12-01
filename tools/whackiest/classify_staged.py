"""Classify staged git changes into a wHACKiest commit prefix."""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .prefixes import PREFIX_PURPOSE, PREFIXES

# path fragment -> prefix (first match wins in tie-break order)
_PATH_RULES: tuple[tuple[str, str], ...] = (
    (r"(^|/)tests/", "checkpoint"),
    (r"test_.*\.py$", "checkpoint"),
    (r"(^|/)docs/", "scribble"),
    (r"README", "scribble"),
    (r"\.md$", "scribble"),
    (r"(^|/)ml/", "brainwave"),
    (r"(^|/)rag/", "brainwave"),
    (r"world_model", "brainwave"),
    (r"(^|/)frontend/", "polish"),
    (r"\.(css|jsx|tsx)$", "polish"),
    (r"(^|/)adapters/", "blueprint"),
    (r"(^|/)backend/", "blueprint"),
    (r"(^|/)producer_service/", "blueprint"),
    (r"(^|/)scripts/", "tune"),
    (r"(^|/)\.github/", "blueprint"),
    (r"(^|/)tools/", "experiment"),
)

_DIFF_TUNE = re.compile(
    r"\b(cache|perf|async|throttle|optimi[sz]e|latency|throughput|batch)\b",
    re.I,
)
_DIFF_UNBREAK = re.compile(
    r"\b(fix|bug|crash|regression|broken|resolve|stuck|hang)\b",
    re.I,
)


@dataclass
class ClassificationResult:
    prefix: str
    description: str
    scores: dict[str, int]
    paths: list[str]

    @property
    def message(self) -> str:
        return f"{self.prefix}: {self.description}"


def _git_staged_paths() -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMRT"],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        return []
    return [p.strip() for p in out.stdout.splitlines() if p.strip()]


def _git_staged_diff() -> str:
    out = subprocess.run(
        ["git", "diff", "--cached", "-U0"],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout if out.returncode == 0 else ""


def _basename_hint(paths: list[str]) -> str:
    if not paths:
        return "update project files"
    parts: list[str] = []
    for p in paths[:4]:
        stem = Path(p).stem.replace("_", " ").replace("-", " ")
        if stem and stem not in parts:
            parts.append(stem)
    if not parts:
        return "update project files"
    if len(parts) == 1:
        return f"update {parts[0]}"
    return f"update {parts[0]} and related"


def classify_staged() -> ClassificationResult:
    paths = _git_staged_paths()
    diff = _git_staged_diff()
    scores: Counter[str] = Counter()

    for path in paths:
        matched = False
        for pattern, prefix in _PATH_RULES:
            if re.search(pattern, path):
                scores[prefix] += 2
                matched = True
                break
        if not matched:
            scores["whack"] += 1

    if _DIFF_TUNE.search(diff):
        scores["tune"] += 3
    if _DIFF_UNBREAK.search(diff):
        scores["unbreak"] += 3

    if paths and all(p.endswith(".md") for p in paths):
        scores["scribble"] += 5

    if not scores:
        prefix = "whack"
    else:
        prefix = max(PREFIXES, key=lambda p: (scores[p], -PREFIXES.index(p)))

    description = _basename_hint(paths)
    if prefix == "brainwave" and any("world_model" in p for p in paths):
        description = "extend world model pipeline"
    elif prefix == "checkpoint":
        description = "add or update tests"
    elif prefix == "scribble":
        description = "update documentation"

    return ClassificationResult(
        prefix=prefix,
        description=description,
        scores=dict(scores),
        paths=paths,
    )


def format_suggestion_block(result: ClassificationResult) -> str:
    lines = [
        f"# wHACKiest suggestion ({PREFIX_PURPOSE.get(result.prefix, result.prefix)}):",
        f"#   {result.message}",
        "#",
        "# Staged paths:",
    ]
    for p in result.paths[:12]:
        lines.append(f"#   - {p}")
    if len(result.paths) > 12:
        lines.append(f"#   … +{len(result.paths) - 12} more")
    lines.append("#")
    lines.append("# Edit the message below (remove these # lines). Format: <prefix>: <description>")
    lines.append("#")
    return "\n".join(lines) + "\n"