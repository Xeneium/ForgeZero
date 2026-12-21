"""Shared workspace-safe environment and .env loading utilities for ForgeZero."""

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from forgezero.paths import WorkspaceBoundaryError, resolve_workspace_path


class EnvParseError(ValueError):
    """Raised when a .env file or environment value is malformed or conflicting."""


def _strip_matching_quotes(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


def _validate_clean_value(key: str, value: str) -> str:
    if "\x00" in value or "\r" in value or "\n" in value:
        raise EnvParseError(f"Environment value for '{key}' contains invalid control characters.")
    return value


def read_dotenv_filtered(
    dotenv_path: Path,
    workspace_root: Path,
    *,
    allowed_prefixes: Iterable[str] = (),
    allowed_keys: Iterable[str] = (),
) -> dict[str, str]:
    """Read only allowlisted keys from a workspace-local .env file with BOM and conflict checks."""
    try:
        resolved = resolve_workspace_path(dotenv_path, workspace_root)
    except WorkspaceBoundaryError as exc:
        raise EnvParseError(str(exc)) from exc

    if not resolved.is_file():
        return {}

    prefixes = tuple(p.upper() for p in allowed_prefixes)
    explicit_keys = frozenset(k.upper() for k in allowed_keys)

    values: dict[str, str] = {}
    for raw_line in resolved.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        raw_key, raw_val = line.split("=", 1)
        norm_key = raw_key.strip().upper()
        if not (norm_key.startswith(prefixes) or norm_key in explicit_keys):
            continue
        cleaned = _validate_clean_value(norm_key, _strip_matching_quotes(raw_val))
        if norm_key in values and values[norm_key] != cleaned:
            raise EnvParseError(
                f"Conflicting duplicate definitions for '{norm_key}' in dotenv file."
            )
        values[norm_key] = cleaned
    return values


def load_env_mapping(
    env: Mapping[str, str] | None = None,
    *,
    dotenv_path: str | Path | None = None,
    workspace_root: str | Path | None = None,
    allowed_prefixes: Iterable[str] = (),
    allowed_keys: Iterable[str] = (),
    prefer_dotenv: bool = False,
) -> dict[str, str]:
    """Merge process environment and optional workspace-local .env with explicit precedence.

    By default (`prefer_dotenv=False`), process environment values override `.env`.
    """
    prefixes = tuple(p.upper() for p in allowed_prefixes)
    explicit_keys = frozenset(k.upper() for k in allowed_keys)

    env_values: dict[str, str] = {}
    source = os.environ if env is None else env
    for raw_key, raw_val in source.items():
        norm_key = raw_key.strip().upper()
        if norm_key.startswith(prefixes) or norm_key in explicit_keys:
            cleaned = _validate_clean_value(norm_key, raw_val)
            if norm_key in env_values and env_values[norm_key] != cleaned:
                raise EnvParseError(
                    f"Conflicting case-variant definitions for '{norm_key}' in environment."
                )
            env_values[norm_key] = cleaned

    dotenv_values: dict[str, str] = {}
    if dotenv_path is not None:
        root = Path(workspace_root) if workspace_root is not None else Path.cwd()
        dotenv_values = read_dotenv_filtered(
            Path(dotenv_path),
            root,
            allowed_prefixes=prefixes,
            allowed_keys=explicit_keys,
        )

    if prefer_dotenv:
        return {**env_values, **dotenv_values}
    return {**dotenv_values, **env_values}


def diagnose_env_key(
    value: str | None,
    *,
    placeholders: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """Return non-secret structural diagnostics for a credential value."""
    if value is None:
        return {"present": False, "is_placeholder": False, "has_whitespace": False, "length": 0}
    stripped = value.strip()
    return {
        "present": bool(stripped),
        "is_placeholder": stripped.lower() in placeholders,
        "has_whitespace": any(ch.isspace() for ch in stripped),
        "length": len(stripped),
    }
