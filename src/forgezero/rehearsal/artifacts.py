"""Atomic, secret-scrubbed artifact bundle writer and SHA-256 manifest builder."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

from forgezero.band.errors import sanitize_band_error
from forgezero.inference.errors import sanitize_error_message
from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.models import (
    ArtifactManifest,
    RehearsalReport,
    RoomTranscriptReport,
    UsageReport,
)

_SECRET_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9_])gsk_[A-Za-z0-9_-]{12,}"),
    re.compile(
        r"(?<![A-Za-z0-9_])band_(?!(?:desktop_export|user_api_key|key_replaced|sdk_transcript)\b)"
        r"[A-Za-z0-9_-]{12,}"
    ),
    re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE),
    re.compile(
        r"(?:api[_-]?key|client[_-]?secret|secret[_-]?key|private[_-]?key|"
        r"password|passwd|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9._-]{16,}",
        re.IGNORECASE,
    ),
)

_HIGH_CONFIDENCE_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")


class ArtifactSecurityError(RuntimeError):
    """Raised when a secret survives redaction or an artifact path escapes workspace."""


def sanitize_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Apply cross-layer Groq + BAND redaction to *text*.

    Warning: Pattern-based redaction is incomplete and is not a confidentiality
    guarantee for unknown secret formats or sensitive task prose.
    """
    secrets = tuple(s for s in extra_secrets if s and len(s) >= 6)
    cleaned = sanitize_error_message(text, secrets=secrets)
    return sanitize_band_error(cleaned, secrets=secrets)


def has_private_key_material(text: str) -> bool:
    """Return True if *text* contains a PEM private key header."""
    return bool(_HIGH_CONFIDENCE_PRIVATE_KEY_RE.search(text))


def assert_no_raw_secrets(payload: str, known_secrets: Iterable[str] = ()) -> None:
    """Fail closed if any known secret string or raw secret pattern appears in *payload*."""
    for secret in known_secrets:
        if secret and len(secret) >= 8 and secret in payload:
            raise ArtifactSecurityError("Known secret value detected in serialized artifact.")
    for idx, pattern in enumerate(_SECRET_LEAK_PATTERNS):
        if pattern.search(payload):
            raise ArtifactSecurityError(
                f"Potential raw credential detected in artifact (rule_index={idx})."
            )


def _atomic_write_text(target: Path, content: str, workspace_root: Path) -> None:
    resolved_target = resolve_workspace_path(target, workspace_root)
    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    resolved_dir = resolve_workspace_path(resolved_target.parent, workspace_root)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{resolved_target.name}.",
        suffix=".tmp",
        dir=str(resolved_dir),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved_target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of *path*."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_directory_for_secrets(
    directory: Path,
    known_secrets: Iterable[str] = (),
) -> tuple[bool, list[str]]:
    """Scan UTF-8 files under *directory* (skipping .git/cache dirs) for raw secrets."""
    findings: list[str] = []
    skip_dirs = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv"}
    for item in sorted(directory.rglob("*")):
        if not item.is_file() or item.is_symlink():
            continue
        if any(part in skip_dirs for part in item.relative_to(directory).parts):
            continue
        try:
            text = item.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        try:
            assert_no_raw_secrets(text, known_secrets=known_secrets)
        except ArtifactSecurityError:
            findings.append(item.relative_to(directory).as_posix())
    return (len(findings) == 0), findings


def write_rehearsal_bundle(
    *,
    workspace_root: Path,
    run_id: str,
    report: RehearsalReport,
    usage: UsageReport,
    transcript: RoomTranscriptReport,
    deliverable_snapshot_dir: Path | None = None,
    known_secrets: Iterable[str] = (),
) -> tuple[Path, ArtifactManifest]:
    """Write validated, secret-free JSON artifacts and SHA-256 manifest atomically."""
    secrets = tuple(s for s in known_secrets if s)
    bundle_dir = resolve_workspace_path(f".forgezero/reports/phase9_{run_id}", workspace_root)
    reports_root = resolve_workspace_path(".forgezero/reports", workspace_root)

    serialized: dict[str, str] = {
        "phase9_rehearsal_report.json": report.model_dump_json(indent=2) + "\n",
        "phase9_usage.json": usage.model_dump_json(indent=2) + "\n",
        "phase9_room_transcript.json": transcript.model_dump_json(indent=2) + "\n",
    }

    for filename, payload in serialized.items():
        assert_no_raw_secrets(payload, known_secrets=secrets)
        _atomic_write_text(bundle_dir / filename, payload, workspace_root)
        _atomic_write_text(reports_root / filename, payload, workspace_root)

    manifest_files: dict[str, str] = {}
    for filename in sorted(serialized):
        file_path = bundle_dir / filename
        manifest_files[f"reports/{filename}"] = sha256_file(file_path)

    if deliverable_snapshot_dir is not None and deliverable_snapshot_dir.is_dir():
        for entry in sorted(deliverable_snapshot_dir.rglob("*")):
            if not entry.is_file():
                continue
            rel = entry.relative_to(deliverable_snapshot_dir).as_posix()
            if rel.startswith(".git/") or rel.startswith(".sentinel_tests/"):
                continue
            manifest_files[f"deliverable/{rel}"] = sha256_file(entry)

    manifest = ArtifactManifest(run_id=run_id, files=manifest_files)
    manifest_json = manifest.model_dump_json(indent=2) + "\n"
    assert_no_raw_secrets(manifest_json, known_secrets=secrets)
    _atomic_write_text(bundle_dir / "phase9_manifest.json", manifest_json, workspace_root)
    _atomic_write_text(reports_root / "phase9_manifest.json", manifest_json, workspace_root)
    return bundle_dir, manifest


def verify_manifest_integrity(
    *,
    manifest: ArtifactManifest,
    bundle_dir: Path,
    deliverable_snapshot_dir: Path | None = None,
) -> tuple[bool, list[str]]:
    """Re-compute SHA-256 checksums and report any missing or tampered files."""
    mismatches: list[str] = []
    for key, expected_sha in manifest.files.items():
        if key.startswith("reports/"):
            target = bundle_dir / key.removeprefix("reports/")
        elif key.startswith("deliverable/") and deliverable_snapshot_dir is not None:
            target = deliverable_snapshot_dir / key.removeprefix("deliverable/")
        else:
            continue
        if not target.is_file():
            mismatches.append(f"missing:{key}")
            continue
        actual_sha = sha256_file(target)
        if actual_sha != expected_sha:
            mismatches.append(f"tampered:{key}")
    return (len(mismatches) == 0), mismatches
