"""wHACKiest commit prefix convention (Brownie Challenge 1)."""

from __future__ import annotations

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

COMMIT_PATTERN = (
    r"^(" + "|".join(PREFIXES) + r"):\s+.{3,}"
)