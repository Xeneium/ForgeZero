"""Unit tests for shared workspace-safe environment and .env loader."""

from pathlib import Path

import pytest

from forgezero.env import EnvParseError, diagnose_env_key, load_env_mapping


def test_env_loader_strips_bom_and_defaults_to_process_env_precedence(tmp_path: Path) -> None:
    """Process env overrides .env by default; prefer_dotenv=True flips precedence."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\ufeffGROQ_API_Key='gsk_from_dotenv'\nUNRELATED_KEY=ignored\n",
        encoding="utf-8",
    )

    merged_default = load_env_mapping(
        env={"GROQ_API_KEY": "gsk_from_env"},
        dotenv_path=env_file,
        workspace_root=tmp_path,
        allowed_prefixes=("GROQ_",),
    )
    assert merged_default["GROQ_API_KEY"] == "gsk_from_env"
    assert "UNRELATED_KEY" not in merged_default

    merged_dotenv = load_env_mapping(
        env={"GROQ_API_KEY": "gsk_from_env"},
        dotenv_path=env_file,
        workspace_root=tmp_path,
        allowed_prefixes=("GROQ_",),
        prefer_dotenv=True,
    )
    assert merged_dotenv["GROQ_API_KEY"] == "gsk_from_dotenv"


def test_env_loader_rejects_conflicting_duplicate_keys_without_leaking_values(
    tmp_path: Path,
) -> None:
    """Conflicting case-variant keys fail closed without echoing secret values."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GROQ_API_KEY=secret_one\nGROQ_API_Key=secret_two\n",
        encoding="utf-8",
    )
    with pytest.raises(EnvParseError, match="Conflicting duplicate") as exc_info:
        load_env_mapping(
            env={},
            dotenv_path=env_file,
            workspace_root=tmp_path,
            allowed_prefixes=("GROQ_",),
        )
    assert "secret_one" not in str(exc_info.value)
    assert "secret_two" not in str(exc_info.value)


def test_env_loader_rejects_external_dotenv_and_control_chars(tmp_path: Path) -> None:
    """External dotenv paths and NUL/newline characters are rejected."""
    with pytest.raises(EnvParseError):
        load_env_mapping(
            env={},
            dotenv_path=Path("../outside.env"),
            workspace_root=tmp_path,
            allowed_prefixes=("GROQ_",),
        )

    with pytest.raises(EnvParseError):
        load_env_mapping(
            env={"GROQ_API_KEY": "bad\nvalue"},
            allowed_prefixes=("GROQ_",),
        )


def test_diagnose_env_key_never_exposes_characters() -> None:
    """Key diagnostics report only boolean/length metadata."""
    diag = diagnose_env_key("gsk_secret_12345", placeholders=frozenset({"changeme"}))
    assert diag == {"present": True, "is_placeholder": False, "has_whitespace": False, "length": 16}
