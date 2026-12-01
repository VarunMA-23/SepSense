#!/usr/bin/env python3
"""Generate personalized README section for SepSense (wHACKiest GitHub Action)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
MARKER_BEGIN = "<!-- WHACKIEST-AUTO:BEGIN -->"
MARKER_END = "<!-- WHACKIEST-AUTO:END -->"


@dataclass
class ProjectProfile:
    name: str
    categories: list[str]
    technologies: list[str]
    features: list[str]
    ml_notes: list[str]
    security_notes: list[str]


def _read_problem_statement() -> str:
    path = _REPO / "docs" / "PROBLEM_STATEMENT.md"
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _detect_technologies() -> list[str]:
    tech: list[str] = []
    if (_REPO / "pyproject.toml").exists():
        tech.append("Python 3.11+ (FastAPI, uvicorn)")
    if (_REPO / "frontend" / "package.json").exists():
        pkg = json.loads((_REPO / "frontend" / "package.json").read_text())
        if "react" in pkg.get("dependencies", {}):
            tech.append("React + Vite")
        if "d3" in pkg.get("dependencies", {}):
            tech.append("D3.js charts")
    if (_REPO / "docker-compose.kafka.yml").exists():
        tech.append("Redpanda/Kafka (local or Confluent)")
    if (_REPO / "ml").is_dir():
        tech.append("XGBoost streaming classifier")
    if (_REPO / "ml" / "world_model").is_dir():
        tech.append("SepsisAgent GRU World Model (optional)")
    if (_REPO / "rag").is_dir():
        tech.append("RAG: ChromaDB + local embeddings + Gemini")
    return tech


def _detect_features() -> list[str]:
    feats: list[str] = []
    if (_REPO / "adapters").is_dir():
        feats.append("Synthetic + MIMIC replay data-source adapters")
    if (_REPO / "backend" / "api" / "unified_consumer.py").exists():
        feats.append("Unified Kafka consumer with SSE vitals/labs/alerts")
    if (_REPO / "frontend" / "src" / "components" / "LiveMonitoring").is_dir():
        feats.append("Live monitoring dashboard with per-patient vitals")
    if (_REPO / "frontend" / "src" / "components" / "WorldModel").is_dir():
        feats.append("World Model counterfactual simulation UI")
    if (_REPO / "scripts" / "run-all.sh").exists():
        feats.append("Local stack scripts (`run-all.sh` / `stop-all.sh`)")
    return feats


def build_profile() -> ProjectProfile:
    categories = ["AI/ML", "Real-time web application"]
    if (_REPO / "rag").is_dir():
        categories.append("Clinical decision support (RAG)")
    return ProjectProfile(
        name="Sepsense",
        categories=categories,
        technologies=_detect_technologies(),
        features=_detect_features(),
        ml_notes=[
            "23-feature XGBoost model with SOFA-style signals and alert throttling",
            "Optional GRU world model for simulated trajectories (not blended into live vitals)",
            "Synthetic vs replay provenance exposed in the UI",
        ],
        security_notes=[
            "Do not commit `_data/`, `.env`, API keys, or MIMIC credentials",
            "Prototype only — not validated for clinical deployment",
        ],
    )


def render_auto_section(profile: ProjectProfile, problem: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        MARKER_BEGIN,
        "## Project snapshot (wHACKiest auto-generated)",
        "",
        f"_Last updated: {ts}. Manual sections above/below this block are preserved._",
        "",
    ]
    if problem:
        lines.extend(["### Problem context", "", problem.split("\n", 1)[-1].strip(), ""])

    lines.extend(
        [
            "### Classification",
            "",
            " | ".join(f"**{c}**" for c in profile.categories),
            "",
            "### Technology stack",
            "",
        ]
    )
    lines.extend(f"- {t}" for t in profile.technologies)
    lines.extend(["", "### Key capabilities", ""])
    lines.extend(f"- {f}" for f in profile.features)

    lines.extend(["", "### AI/ML notes", ""])
    lines.extend(f"- {n}" for n in profile.ml_notes)

    lines.extend(["", "### Security & data", ""])
    lines.extend(f"- {n}" for n in profile.security_notes)

    lines.extend(
        [
            "",
            "### Commit convention (wHACKiest)",
            "",
            "Use `<prefix>: <description>` — e.g. `brainwave: extend world model worker`, "
            "`unbreak: fix vitals SSE backlog`, `scribble: update setup guide`.",
            "",
            "Install hooks: `pip install pre-commit && pre-commit install "
            "-t pre-commit -t prepare-commit-msg -t commit-msg`",
            "",
            MARKER_END,
            "",
        ]
    )
    return "\n".join(lines)


def update_readme(content: str, auto_block: str) -> str:
    if MARKER_BEGIN in content and MARKER_END in content:
        pattern = re.compile(
            re.escape(MARKER_BEGIN) + r".*?" + re.escape(MARKER_END),
            re.DOTALL,
        )
        return pattern.sub(auto_block.strip(), content)

    # First run: append before "## Data notice" if present, else at end
    insert_at = content.find("## Data notice")
    if insert_at == -1:
        insert_at = len(content)
    return content[:insert_at].rstrip() + "\n\n" + auto_block + content[insert_at:]


def main() -> int:
    readme = _REPO / "README.md"
    if not readme.exists():
        print("README.md not found", flush=True)
        return 1

    profile = build_profile()
    problem = _read_problem_statement()
    block = render_auto_section(profile, problem)
    original = readme.read_text(encoding="utf-8")
    updated = update_readme(original, block)

    if updated == original:
        print("README auto-section unchanged.", flush=True)
        return 0

    readme.write_text(updated, encoding="utf-8")
    print("README.md updated (WHACKIEST auto block only).", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())