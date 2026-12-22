"""Clean-environment delivery packager and deterministic reproducible release builder."""

from __future__ import annotations

import gzip
import os
import platform
import re
import shutil
import tarfile
import tempfile
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import ArtifactSecurityError, assert_no_raw_secrets, sha256_file
from forgezero.reliability.limits import FactoryLimitsProfile, default_rehearsal_limits
from forgezero.sandbox import SandboxController
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.execution import ExecutionTools
from forgezero.tools.git_ops import GitTools
from forgezero.verification.models import GeneratedAcceptanceSuite

COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$")
_FORBIDDEN_PARTS = frozenset(
    {
        ".git",
        ".venv",
        ".forgezero",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".sentinel_tests",
    }
)
_FORBIDDEN_SUFFIXES = (
    ".secret.json",
    ".secrets.json",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".kdbx",
    ".dpapi",
    ".ovpn",
)
_FORBIDDEN_EXACT_LOWER = frozenset(
    {"credentials.json", ".netrc", ".pypirc", ".npmrc", "serviceaccountkey.json"}
)
_FORBIDDEN_PREFIXES = ("id_rsa", "id_ed25519", "service-account")


class ReleaseSecurityError(RuntimeError):
    """Raised when forbidden files, secrets, or invalid paths are found during packaging."""


class ReleaseManifest(BaseModel):
    """Tamper-evident manifest for a packaged clean-environment ForgeZero release."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    source_commit_sha: str
    archive_filename: str
    archive_sha256: str
    reproducible_double_build_match: bool | None = None
    python_version: str
    uv_lock_sha256: str | None = None
    docker_image: str
    file_count: int = Field(ge=0)
    files: dict[str, str]
    clean_room_status: str
    pytest_ok: bool | None = None
    ruff_ok: bool | None = None
    cleanup_ok: bool | None = None
    secret_scan_clean: bool
    usage_summary: dict[str, Any] = Field(default_factory=dict)
    allow_execution_default: bool = False
    created_at: str


def _is_forbidden_rel(rel_posix: str) -> bool:
    parts = [p for p in Path(rel_posix).parts if p not in {".", ""}]
    for part in parts:
        lower = part.rstrip(". ").lower()
        if (
            lower in _FORBIDDEN_PARTS
            or lower in _FORBIDDEN_EXACT_LOWER
            or lower == ".env"
            or lower.startswith(".env.")
            or lower.startswith(_FORBIDDEN_PREFIXES)
        ):
            return True
    return any(rel_posix.rstrip(". ").lower().endswith(suf) for suf in _FORBIDDEN_SUFFIXES)


def _atomic_write(target: Path, content: str, workspace_root: Path) -> None:
    resolved = resolve_workspace_path(target, workspace_root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{resolved.name}.",
        suffix=".tmp",
        dir=str(resolved.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def build_deterministic_tar_gz(source_dir: Path, archive_path: Path) -> str:
    """Create a deterministic tar.gz archive (fixed mtime/uid/gid/names/modes)."""
    files = sorted(
        (p for p in source_dir.rglob("*") if p.is_file() and not p.is_symlink()),
        key=lambda p: p.relative_to(source_dir).as_posix(),
    )
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with archive_path.open("wb") as raw_out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tf:
                for path in files:
                    rel = path.relative_to(source_dir).as_posix()
                    data = path.read_bytes()
                    info = tarfile.TarInfo(name=rel)
                    info.size = len(data)
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mode = 0o755 if data.startswith(b"#!") else 0o644
                    import io

                    tf.addfile(info, io.BytesIO(data))
    return sha256_file(archive_path)


class ReleasePackager:
    """Exports an exact commit SHA, scans, verifies in clean-room Docker, and packages."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        output_parent: Path | None = None,
        limits_profile: FactoryLimitsProfile | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.output_parent = (
            resolve_workspace_path(output_parent, self.workspace_root)
            if output_parent is not None
            else resolve_workspace_path(".forgezero/releases", self.workspace_root)
        )
        self.limits = limits_profile if limits_profile is not None else default_rehearsal_limits()
        self.extra_secrets = tuple(s for s in extra_secrets if s)

    def package(
        self,
        *,
        source_repo: Path,
        commit_sha: str,
        run_id: str,
        acceptance_suites: Sequence[GeneratedAcceptanceSuite] = (),
        usage_summary: dict[str, Any] | None = None,
        sandbox_controller: SandboxController | None = None,
        confirm_clean_room_docker: bool = False,
        double_check_reproducible: bool = False,
        run_ruff: bool = True,
        ignore_exe002: bool = False,
        docker_image: str = "forgezero-sandbox:phase1",
    ) -> tuple[Path, ReleaseManifest]:
        """Run the full fail-closed clean-environment release packaging pipeline."""
        cleaned_sha = commit_sha.strip()
        if not COMMIT_SHA_RE.fullmatch(cleaned_sha):
            raise ReleaseSecurityError(
                f"Invalid commit_sha {commit_sha!r}; expected exact 7-40 hex SHA."
            )
        cleaned_id = run_id.strip()
        if not RUN_ID_RE.fullmatch(cleaned_id):
            raise ReleaseSecurityError(f"Invalid run_id {run_id!r}.")

        release_dir = resolve_workspace_path(cleaned_id, self.output_parent)
        if release_dir.exists():
            shutil.rmtree(release_dir, ignore_errors=True)
        app_dir = release_dir / "app"
        app_dir.mkdir(parents=True, exist_ok=True)

        # 1. Exact-commit export via GitTools (excludes dirty edits, .git/, etc.)
        git = GitTools(source_repo, workspace_root=self.workspace_root)
        export_res = git.export_commit_snapshot(cleaned_sha, app_dir)
        if not export_res.get("ok"):
            shutil.rmtree(release_dir, ignore_errors=True)
            raise ReleaseSecurityError(f"Exact-commit export failed: {export_res.get('error')}")

        # 2. Blocklist, size bound, and secret scan across app/
        file_hashes: dict[str, str] = {}
        total_bytes = 0
        for entry in sorted(app_dir.rglob("*")):
            if not entry.is_file():
                continue
            rel = entry.relative_to(app_dir).as_posix()
            if _is_forbidden_rel(rel):
                shutil.rmtree(release_dir, ignore_errors=True)
                raise ReleaseSecurityError(f"Forbidden file found in release tree: {rel!r}.")
            size = entry.stat().st_size
            total_bytes += size
            if total_bytes > self.limits.max_release_bytes:
                shutil.rmtree(release_dir, ignore_errors=True)
                raise ReleaseSecurityError(
                    f"Release payload exceeds max_release_bytes ({self.limits.max_release_bytes})."
                )
            text = entry.read_text(encoding="utf-8", errors="replace")
            try:
                assert_no_raw_secrets(text, known_secrets=self.extra_secrets)
            except ArtifactSecurityError as exc:
                shutil.rmtree(release_dir, ignore_errors=True)
                raise ReleaseSecurityError(
                    f"Secret pattern detected in release file {rel!r}: {exc}"
                ) from exc
            file_hashes[rel] = sha256_file(entry)

        # Optional separate verification bundle (never mixed inside app/)
        if acceptance_suites:
            ver_dir = release_dir / "verification_bundle"
            ver_dir.mkdir(parents=True, exist_ok=True)
            for suite in acceptance_suites:
                target = resolve_workspace_path(suite.test_filename, ver_dir)
                target.write_text(suite.test_code, encoding="utf-8", newline="\n")

        # 3. Clean-room independent Docker verification
        clean_room_status = "SKIPPED_DRY_RUN"
        pytest_ok: bool | None = None
        ruff_ok: bool | None = None
        cleanup_ok: bool | None = None

        if confirm_clean_room_docker:
            ctrl = sandbox_controller
            if ctrl is None:
                ctrl = SandboxController(
                    self.workspace_root,
                    policy=SandboxPolicy(allow_execution=True, image=docker_image),
                )
            if not ctrl.policy.allow_execution:
                clean_room_status = "EXECUTION_BLOCKED"
            else:
                tmp_verify = resolve_workspace_path(
                    f".forgezero/tmp/cleanroom_{cleaned_id}_{uuid.uuid4().hex[:8]}",
                    self.workspace_root,
                )
                try:
                    shutil.copytree(app_dir, tmp_verify)
                    exe = ExecutionTools(ctrl, tmp_verify)
                    cleanup_ok = True
                    if acceptance_suites:
                        t_dir = tmp_verify / ".sentinel_tests"
                        t_dir.mkdir(parents=True, exist_ok=True)
                        args = ["-q", "-o", "pythonpath=."]
                        for suite in acceptance_suites:
                            (t_dir / suite.test_filename).write_text(
                                suite.test_code, encoding="utf-8", newline="\n"
                            )
                            args.append(f".sentinel_tests/{suite.test_filename}")
                        pt = exe.run_pytest(args)
                        pytest_ok = bool(pt.get("ok"))
                        cleanup_ok = cleanup_ok and (pt.get("cleanup_ok") is True)
                    else:
                        pt = exe.run_python_version()
                        pytest_ok = bool(pt.get("ok"))
                        cleanup_ok = cleanup_ok and (pt.get("cleanup_ok") is True)

                    if run_ruff:
                        ruff_args = ["check", "--exclude", ".sentinel_tests"]
                        if ignore_exe002:
                            ruff_args.extend(["--ignore", "EXE002"])
                        ruff_args.append(".")
                        rf = exe.run_ruff(ruff_args)
                        ruff_ok = bool(rf.get("ok"))
                        cleanup_ok = cleanup_ok and (rf.get("cleanup_ok") is True)

                    all_ok = bool(pytest_ok) and (ruff_ok is not False) and bool(cleanup_ok)
                    clean_room_status = "PASSED" if all_ok else "FAILED"
                finally:
                    shutil.rmtree(tmp_verify, ignore_errors=True)

        # 4. Deterministic reproducible archive
        archive_filename = f"{cleaned_id}_app.tar.gz"
        archive_path = release_dir / archive_filename
        archive_sha = build_deterministic_tar_gz(app_dir, archive_path)

        repro_match: bool | None = None
        if double_check_reproducible:
            second_path = release_dir / f".repro_{cleaned_id}.tar.gz"
            try:
                second_sha = build_deterministic_tar_gz(app_dir, second_path)
                repro_match = archive_sha == second_sha
            finally:
                second_path.unlink(missing_ok=True)

        uv_lock_path = self.workspace_root / "uv.lock"
        uv_lock_sha = sha256_file(uv_lock_path) if uv_lock_path.is_file() else None

        manifest = ReleaseManifest(
            run_id=cleaned_id,
            source_commit_sha=cleaned_sha,
            archive_filename=archive_filename,
            archive_sha256=archive_sha,
            reproducible_double_build_match=repro_match,
            python_version=platform.python_version(),
            uv_lock_sha256=uv_lock_sha,
            docker_image=docker_image,
            file_count=len(file_hashes),
            files=file_hashes,
            clean_room_status=clean_room_status,
            pytest_ok=pytest_ok,
            ruff_ok=ruff_ok,
            cleanup_ok=cleanup_ok,
            secret_scan_clean=True,
            usage_summary=usage_summary or {},
            allow_execution_default=SandboxPolicy().allow_execution,
            created_at=datetime.now(UTC).isoformat(),
        )
        manifest_json = manifest.model_dump_json(indent=2) + "\n"
        assert_no_raw_secrets(manifest_json, known_secrets=self.extra_secrets)
        _atomic_write(release_dir / "RELEASE_MANIFEST.json", manifest_json, self.workspace_root)

        checksums = f"{archive_sha}  {archive_filename}\n"
        checksums += (
            f"{sha256_file(release_dir / 'RELEASE_MANIFEST.json')}  RELEASE_MANIFEST.json\n"
        )
        _atomic_write(release_dir / "CHECKSUMS.sha256", checksums, self.workspace_root)
        return release_dir, manifest


def verify_release_bundle(release_dir: Path) -> tuple[bool, list[str]]:
    """Verify RELEASE_MANIFEST.json, archive SHA-256, and packaged file digests."""
    mismatches: list[str] = []
    manifest_path = release_dir / "RELEASE_MANIFEST.json"
    if not manifest_path.is_file():
        return False, ["missing:RELEASE_MANIFEST.json"]
    try:
        manifest = ReleaseManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return False, [f"invalid_manifest:{exc}"]

    archive_path = release_dir / manifest.archive_filename
    if not archive_path.is_file():
        mismatches.append(f"missing:{manifest.archive_filename}")
    elif sha256_file(archive_path) != manifest.archive_sha256:
        mismatches.append(f"tampered:{manifest.archive_filename}")

    app_dir = release_dir / "app"
    for rel, expected_sha in manifest.files.items():
        fp = app_dir / rel
        if not fp.is_file():
            mismatches.append(f"missing:app/{rel}")
        elif sha256_file(fp) != expected_sha:
            mismatches.append(f"tampered:app/{rel}")

    return (len(mismatches) == 0), mismatches
