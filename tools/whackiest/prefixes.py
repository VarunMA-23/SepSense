"""wHACKiest commit prefix convention (Brownie Challenge 1)."""

from __future__ import annotations

import re

PREFIXES: tuple[str, ...] = (
    "whack",
    "unbreak",
    "polish",
    "brainwave",
    "experiment",
    "blueprint",
    "scribble",
    "tune",
    "checkpoint",
)

# Conventional-commit aliases accepted in CI / commit-msg (map to wHACKiest intent in docs).
ACCEPTED_PREFIXES: tuple[str, ...] = PREFIXES + (
    "fix",
    "feat",
    "chore",
    "docs",
    "test",
    "ci",
)

PREFIX_PURPOSE: dict[str, str] = {
    "whack": "New features",
    "unbreak": "Bug fixes",
    "polish": "UI/UX improvements",
    "brainwave": "AI/ML implementations",
    "experiment": "Experiments and prototypes",
    "blueprint": "Architecture and refactoring",
    "scribble": "Documentation",
    "tune": "Performance improvements",
    "checkpoint": "Testing and validation",
}

COMMIT_PATTERN = r"^(" + "|".join(ACCEPTED_PREFIXES) + r"):\s+.{3,}"


def commit_subject_regex() -> re.Pattern[str]:
    return re.compile(COMMIT_PATTERN)