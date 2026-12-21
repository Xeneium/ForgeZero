"""Unit tests for Phase 10 read-only scripts/ops/doctor.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.ops.doctor import run_doctor


def test_doctor_read_only_detects_bom_and_shadow_env_without_leaking_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canary_dotenv = "gsk_dotenv_canary_secret_111111"
    canary_proc = "gsk_proc_canary_secret_222222"
    (tmp_path / ".gitignore").write_text(
        ".env\n.forgezero/\n.uv_cache/\n.pytest_tmp/\n*.secret.json\n*.db\n*.sqlite*\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_bytes(f"\ufeffGROQ_API_KEY={canary_dotenv}\n".encode())
    (tmp_path / "docker" / "sandbox").mkdir(parents=True)
    (tmp_path / "docker" / "sandbox" / "Dockerfile").write_text(
        "FROM python:3.13-slim\nRUN pip install pytest==9.2.0 ruff==0.17.7\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GROQ_API_KEY", canary_proc)

    report = run_doctor(workspace_root=tmp_path, check_docker=False)
    serialized = json.dumps(report)
    assert canary_dotenv not in serialized
    assert canary_proc not in serialized

    by_name = {c["check"]: c for c in report["checks"]}
    assert by_name["allow_execution_default_false"]["status"] == "PASS"
    assert by_name["dotenv_structure"]["status"] == "WARN"  # UTF-8 BOM detected
    assert by_name["env_shadow_warning"]["status"] == "WARN"  # process env differs from .env
    assert by_name["dockerfile_pins"]["status"] == "WARN"  # floating base image tag
