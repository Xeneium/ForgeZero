"""Unit tests for Phase 10 deterministic ReleasePackager and integrity verification."""

from __future__ import annotations

import hashlib
import tarfile
from pathlib import Path

import pytest

from forgezero.release import (
    ReleasePackager,
    ReleaseSecurityError,
    build_deterministic_tar_gz,
    verify_release_bundle,
)
from forgezero.sandbox import SandboxController, SandboxExecutionResult
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools
from forgezero.verification.models import GeneratedAcceptanceSuite


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    ws = WorkspaceTools(repo, workspace_root=tmp_path)
    git.init_repo()
    ws.write_file("schedule.py", "def ok() -> int:\n    return 1\n")
    sha = str(git.git_commit("Initial schedule module")["commit_sha"])
    # Dirty edit that must be excluded from packaged release
    ws.write_file("schedule.py", "def ok() -> int:\n    return 999  # DIRTY\n")
    return repo, sha


def test_release_packager_deterministic_clean_room_and_tamper_detection(tmp_path: Path) -> None:
    repo, sha = _init_repo(tmp_path)
    test_code = "from schedule import ok\n\n\ndef test_ok() -> None:\n    assert ok() == 1\n"
    suite = GeneratedAcceptanceSuite(
        task_id="T-001",
        test_filename="test_schedule.py",
        test_code=test_code,
        criteria_covered=["ok() returns 1"],
        code_sha256=hashlib.sha256(test_code.encode("utf-8")).hexdigest(),
    )

    ctrl = SandboxController(tmp_path, policy=SandboxPolicy(allow_execution=True))
    ctrl.run = lambda *a, **kw: SandboxExecutionResult(  # type: ignore[method-assign]
        exit_code=0,
        stdout="1 passed\n",
        stderr="",
        truncated=False,
        timed_out=False,
        cleanup_ok=True,
        container_name="mock-cr",
        command=("docker", "run"),
    )

    packager = ReleasePackager(workspace_root=tmp_path)
    rel_dir, manifest = packager.package(
        source_repo=repo,
        commit_sha=sha,
        run_id="rel-001",
        acceptance_suites=[suite],
        sandbox_controller=ctrl,
        confirm_clean_room_docker=True,
        double_check_reproducible=True,
    )
    assert manifest.reproducible_double_build_match is True
    assert manifest.clean_room_status == "PASSED"
    assert manifest.pytest_ok is True
    assert manifest.ruff_ok is True
    assert manifest.allow_execution_default is False
    assert "DIRTY" not in (rel_dir / "app" / "schedule.py").read_text(encoding="utf-8")
    assert not (rel_dir / "app" / ".git").exists()
    assert not (rel_dir / "app" / "test_schedule.py").exists()
    assert (rel_dir / "verification_bundle" / "test_schedule.py").is_file()

    ok, mismatches = verify_release_bundle(rel_dir)
    assert ok is True and mismatches == []

    # Tampering a single byte fails integrity verification
    archive = rel_dir / manifest.archive_filename
    archive.write_bytes(archive.read_bytes() + b"X")
    ok2, mismatches2 = verify_release_bundle(rel_dir)
    assert ok2 is False and f"tampered:{manifest.archive_filename}" in mismatches2


def test_release_packager_rejects_secrets_and_invalid_sha(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    ws = WorkspaceTools(repo, workspace_root=tmp_path)
    git.init_repo()
    ws.write_file("leak.py", 'API_KEY = "gsk_committed_secret_1234567890"\n')
    sha = str(git.git_commit("Commit with secret")["commit_sha"])

    packager = ReleasePackager(workspace_root=tmp_path)
    with pytest.raises(ReleaseSecurityError, match="Secret pattern detected"):
        packager.package(source_repo=repo, commit_sha=sha, run_id="rel-leak")

    with pytest.raises(ReleaseSecurityError, match="exact 7-40 hex SHA"):
        packager.package(source_repo=repo, commit_sha="HEAD", run_id="rel-badsha")


def test_release_packager_clean_room_fails_on_timeout_or_cleanup_false(tmp_path: Path) -> None:
    repo, sha = _init_repo(tmp_path)
    ctrl = SandboxController(tmp_path, policy=SandboxPolicy(allow_execution=True))
    ctrl.run = lambda *a, **kw: SandboxExecutionResult(  # type: ignore[method-assign]
        exit_code=0,
        stdout="",
        stderr="",
        truncated=False,
        timed_out=True,
        cleanup_ok=False,
        container_name="mock-to",
        command=("docker", "run"),
    )
    packager = ReleasePackager(workspace_root=tmp_path)
    _, manifest = packager.package(
        source_repo=repo,
        commit_sha=sha,
        run_id="rel-to",
        sandbox_controller=ctrl,
        confirm_clean_room_docker=True,
    )
    assert manifest.clean_room_status == "FAILED"
    assert manifest.cleanup_ok is False


def test_deterministic_tar_preserves_shebang_mode_only(tmp_path: Path) -> None:
    src = tmp_path / "pkg"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (src / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    archive = tmp_path / "out.tar.gz"
    build_deterministic_tar_gz(src, archive)
    with tarfile.open(archive, "r:gz") as tf:
        modes = {m.name: m.mode for m in tf.getmembers()}
    assert modes["app.py"] == 0o644
    assert modes["run.sh"] == 0o755
