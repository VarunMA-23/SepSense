# wHACKiest automation (Brownie Challenge 1)

## Commit prefixes

| Prefix | Purpose |
| --- | --- |
| `whack` | New features |
| `unbreak` | Bug fixes |
| `polish` | UI/UX |
| `brainwave` | AI/ML |
| `experiment` | Experiments |
| `blueprint` | Architecture / refactor |
| `scribble` | Documentation |
| `tune` | Performance |
| `checkpoint` | Tests |

Format: `prefix: short description` (e.g. `unbreak: resolve API timeout issue`).

CI also accepts conventional aliases (`fix`, `feat`, `chore`, `docs`, `test`, `ci`) so PR checks align with typical commit habits.

## Local pre-commit hooks

```bash
uv sync
uv pip install pre-commit   # or: uv sync --extra dev
pre-commit install -t pre-commit -t prepare-commit-msg -t commit-msg
```

On `git commit`, staged files are classified and a suggested message is added to the editor (comments). The `commit-msg` hook enforces the prefix format.

Bypass format check only for merge/revert commits (automatic messages).

## GitHub Actions

| Workflow | Trigger | Purpose |
| --- | --- | --- |
| `ci.yml` | push / PR | pytest + frontend lint/build |
| `whackiest-validate-commits.yml` | PR | All branch commits match wHACKiest format |
| `whackiest-readme.yml` | push (code paths) / manual | Refresh README block between `WHACKIEST-AUTO` markers |

## README generator

- Reads `docs/PROBLEM_STATEMENT.md` and repo layout.
- Updates only the block between `<!-- WHACKIEST-AUTO:BEGIN -->` and `<!-- WHACKIEST-AUTO:END -->` in `README.md`.
- Manual documentation outside that block is preserved.