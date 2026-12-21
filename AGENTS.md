# Repository Guidelines

## Project Structure & Module Organization

ForgeZero is a Python 3.13 project using a `src` layout. Application code lives in `src/forgezero/`, organized by responsibility: `agents/`, `band/`, `inference/`, `planning/`, `repair/`, `rehearsal/`, `tools/`, and `verification/`. Tests are in `tests/`, with files named after the component under test. Operational and verification scripts live in `scripts/`, the sandbox image definition is in `docker/sandbox/`, and phase documentation is in `docs/`.

## Build, Test, and Development Commands

- `uv sync --group dev` installs the project and development dependencies from the lockfile.
- `uv run pytest` runs the test suite; use `uv run pytest tests/test_foundation.py` for a focused run.
- `uv run ruff check .` checks lint rules and import ordering.
- `uv run ruff format --check .` checks formatting; use `uv run ruff format .` to apply it.
- `uv build` builds the package using Hatchling.

Run commands from the repository root. Scripts under `scripts/` provide component-specific verification; check their options and prerequisites before running them, particularly for live services or Docker.

## Coding Style & Naming Conventions

Use four-space indentation, type annotations where practical, and clear Python docstrings. Follow existing `snake_case` module, function, and variable names and `PascalCase` class names. Ruff targets Python 3.13, enforces a 100-character line length, and checks errors, imports, modernization, and common bugs. Run its lint and format checks before submitting changes.

## Testing Guidelines

Use pytest and place tests in `tests/test_<component>.py`; name test functions `test_<behavior>`. Add focused tests for changed behavior and boundary cases, including failures. Run the relevant tests and the full suite when appropriate. No coverage threshold is configured.

## Commit & Pull Request Guidelines

The repository has no commit history yet, so no established message convention can be inferred. Use concise, imperative commit subjects describing the change. Pull requests should explain the problem and solution, list verification performed, and link relevant issues when available. Include screenshots when a change affects a visual interface.

## Security & Configuration

Copy `.env.example` to `.env` for local configuration and keep real credentials out of commits and logs. Runtime state in `.forgezero/` and local databases are ignored. Respect workspace boundaries and use the sandbox for untrusted execution; application path checks alone do not provide OS-level isolation.
