"""Additive offline CPU-only Docker HTTP service & UI verifier (Exposure-ready)."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from forgezero.inference.errors import sanitize_error_message
from forgezero.rehearsal.artifacts import assert_no_raw_secrets
from forgezero.sandbox import _clean_host_env
from forgezero.sandbox_policy import (
    _IMAGE_REF_RE,
    SandboxConfigError,
    SandboxPolicy,
    is_privileged_user,
    validate_policy,
)
from forgezero.tools.workspace import is_blocked_relative_path

_SAFE_RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,31}$")
_EXTERNAL_CDN_RE = re.compile(r"(?:src|href)\s*=\s*[\"']https?://", re.IGNORECASE)
_BROKEN_TEMPLATE_RE = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})")
_FORBIDDEN_BUILD_FILES = frozenset({".env", ".git", ".venv", "__pycache__", ".forgezero"})
_FORBIDDEN_CREDENTIAL_FILENAMES = frozenset({"credentials.json", ".npmrc", ".netrc"})
_FORBIDDEN_CREDENTIAL_SUFFIXES = (
    ".secret.json",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
)
_MAX_SCAN_FILE_BYTES = 2_000_000


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return path.is_symlink() or (is_junction is not None and is_junction(path))


def _is_dockerfile_name(name: str) -> bool:
    lower = name.lower()
    return (
        lower == "dockerfile"
        or lower.startswith("dockerfile.")
        or lower.endswith(".dockerfile")
        or lower == "containerfile"
        or lower.startswith("containerfile.")
        or lower.endswith(".containerfile")
    )


def _has_candidate_dockerfile(snapshot_dir: Path) -> bool:
    for entry in snapshot_dir.rglob("*"):
        if entry.is_file() and _is_dockerfile_name(entry.name):
            return True
    return False


_DEFAULT_ALLOWED_BASE_PREFIXES: tuple[str, ...] = (
    "python:3.13-slim",
    "python:3.12-slim",
    "python:3.11-slim",
    "node:20-slim",
    "node:22-slim",
    "golang:1.2",
    "rust:1.",
)
_DANGEROUS_DF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("privileged_flag", re.compile(r"--privileged\b", re.IGNORECASE)),
    ("network_host_flag", re.compile(r"--network\s*=\s*host\b", re.IGNORECASE)),
    ("security_insecure_flag", re.compile(r"--security\s*=\s*insecure\b", re.IGNORECASE)),
    (
        "build_mount_secret_or_bind",
        re.compile(r"--mount\s*=\s*[^\s]*type\s*=\s*(?:secret|ssh|bind)\b", re.IGNORECASE),
    ),
    (
        "remote_add_url",
        re.compile(
            r"^\s*ADD\s+(?:--[^\s]+\s+)*(?:https?://|git://|ssh://|ftp://|git@)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "add_archive_extract",
        re.compile(
            r"^\s*ADD\s+(?:--[^\s]+\s+)*[^\n]*\.(?:tar(?:\.(?:gz|bz2|xz))?|tgz|zip|gz|bz2|xz)\b",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    ("pipe_shell_download", re.compile(r"(?:curl|wget)[^\n|]*\|\s*(?:sh|bash)\b", re.IGNORECASE)),
    (
        "copy_secret_file",
        re.compile(
            r"^\s*(?:COPY|ADD)\s+[^\n]*(?:\.env\b|\.secret\.json|\.secrets\.json|\.pem\b|\.key\b"
            r"|credentials\.json|id_rsa|id_ed25519|\.git\b|\.forgezero\b)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    ("docker_sock_volume", re.compile(r"/var/run/docker\.sock", re.IGNORECASE)),
    ("etc_shadow_access", re.compile(r"/etc/shadow\b", re.IGNORECASE)),
)
_SECRET_NAME_RE = re.compile(
    r"^[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|ACCESS_KEY)"
    r"[A-Z0-9_]*$",
    re.IGNORECASE,
)
_DIGEST_RE = re.compile(r"^@sha256:[0-9a-f]{64}$", re.IGNORECASE)
_IMAGE_SUFFIX_RE = re.compile(r"^(?:-[A-Za-z0-9._-]+)?(?:@sha256:[0-9a-f]{64})?$", re.IGNORECASE)
_BLOCKED_DF_INSTRUCTIONS = frozenset({"ONBUILD", "SHELL", "HEALTHCHECK"})


def _join_dockerfile_instructions(dockerfile_text: str) -> tuple[list[str], list[str]]:
    """Join backslash continuations and reject unsafe parser directives."""
    issues: list[str] = []
    instructions: list[str] = []
    buf: list[str] = []
    in_directives = True

    for raw_line in dockerfile_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if not buf:
                continue
            continue
        if stripped.startswith("#"):
            if in_directives:
                m_dir = re.match(r"^#\s*(syntax|escape)\s*=\s*(.+)$", stripped, re.IGNORECASE)
                if m_dir:
                    d_name = m_dir.group(1).lower()
                    d_val = m_dir.group(2).strip()
                    if d_name == "syntax":
                        issues.append("custom_syntax_directive_blocked")
                    elif d_name == "escape" and d_val != "\\":
                        issues.append("non_backslash_escape_directive")
            continue
        in_directives = False
        if stripped.endswith("\\"):
            buf.append(stripped[:-1].rstrip())
        else:
            buf.append(stripped)
            instructions.append(" ".join(part for part in buf if part))
            buf.clear()

    if buf:
        instructions.append(" ".join(part for part in buf if part))
    return instructions, issues


def _is_allowed_base_image(img: str, allowed_base_prefixes: Sequence[str]) -> bool:
    img_lower = img.lower()
    if img_lower == "scratch":
        return True
    if img_lower.endswith(":latest"):
        return False
    for prefix in allowed_base_prefixes:
        p_lower = prefix.lower()
        if img_lower.startswith(p_lower):
            suffix = img[len(prefix) :]
            if _IMAGE_SUFFIX_RE.fullmatch(suffix):
                return True
    return False


class DockerfileAuditResult(BaseModel):
    """Deterministic static audit verdict for a candidate stage Dockerfile."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    base_images: list[str] = Field(default_factory=list)
    final_user: str | None = None
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def audit_candidate_dockerfile(
    dockerfile_text: str,
    *,
    allowed_base_prefixes: Sequence[str] = _DEFAULT_ALLOWED_BASE_PREFIXES,
) -> DockerfileAuditResult:
    """Statically validate a candidate Dockerfile before opt-in offline --pull=false build."""
    issues: list[str] = []
    warnings: list[str] = []
    base_images: list[str] = []
    stage_aliases: set[str] = set()
    final_user: str | None = None

    if not dockerfile_text or not dockerfile_text.strip():
        return DockerfileAuditResult(passed=False, issues=["empty_dockerfile"])

    instructions, directive_issues = _join_dockerfile_instructions(dockerfile_text)
    issues.extend(directive_issues)
    joined_text = "\n".join(instructions)

    for label, pat in _DANGEROUS_DF_PATTERNS:
        if pat.search(joined_text):
            issues.append(label)

    for inst in instructions:
        tokens = inst.split()
        if not tokens:
            continue
        op = tokens[0].upper()
        rest = inst[len(tokens[0]) :].strip()

        if op in _BLOCKED_DF_INSTRUCTIONS:
            issues.append(f"blocked_instruction:{op.lower()}")
            continue

        if op == "FROM":
            img = ""
            alias = ""
            toks = rest.split()
            idx = 0
            while idx < len(toks) and toks[idx].startswith("--"):
                if toks[idx].lower().startswith("--platform="):
                    idx += 1
                    continue
                issues.append(f"disallowed_from_flag:{toks[idx]}")
                idx += 1
            if idx < len(toks):
                img = toks[idx]
                idx += 1
            if idx + 1 < len(toks) and toks[idx].upper() == "AS":
                alias = toks[idx + 1].lower()
            if not img:
                issues.append("missing_from_image")
                continue
            base_images.append(img)
            img_lower = img.lower()
            if img_lower != "scratch" and img_lower not in stage_aliases:
                if not _is_allowed_base_image(img, allowed_base_prefixes):
                    issues.append(f"disallowed_base_image:{img}")
                elif "@sha256:" not in img_lower:
                    warnings.append(f"base_image_not_digest_pinned:{img}")
            if "@" in img and not re.search(r"@sha256:[0-9a-f]{64}$", img, re.IGNORECASE):
                issues.append(f"malformed_base_digest:{img}")
            if alias:
                stage_aliases.add(alias)
            # Reset final_user per stage so last stage must explicitly drop root.
            final_user = None
        elif op == "USER":
            final_user = rest.strip()
        elif op in {"ENV", "ARG"}:
            for item in rest.split():
                key_name = item.split("=", 1)[0].strip()
                if _SECRET_NAME_RE.fullmatch(key_name):
                    issues.append("secret_env_or_arg")
                    break
        elif op in {"COPY", "ADD"}:
            for tok in rest.split():
                if tok.lower().startswith("--from="):
                    src_stage = tok.split("=", 1)[1].strip().lower()
                    if src_stage not in stage_aliases:
                        issues.append(f"external_copy_from:{src_stage}")
            args_only = [t for t in rest.split() if not t.startswith("--")]
            if args_only and args_only[0] in {".", "./"}:
                warnings.append("copy_all_build_context")

    if not base_images:
        issues.append("no_from_instruction")
    if is_privileged_user(final_user):
        issues.append("final_stage_runs_as_root_or_unspecified")

    dedup_issues = list(dict.fromkeys(issues))
    dedup_warnings = list(dict.fromkeys(warnings))
    return DockerfileAuditResult(
        passed=not dedup_issues,
        base_images=base_images,
        final_user=final_user,
        issues=dedup_issues,
        warnings=dedup_warnings,
    )


class ServiceVerificationError(ValueError):
    """Raised when a service probe violates loopback or security boundaries."""


class ServiceProbeSpec(BaseModel):
    """Single loopback HTTP probe executed inside an isolated --network=none container."""

    model_config = ConfigDict(extra="forbid")

    url: str
    method: Literal["GET", "HEAD"] = "GET"
    expected_status: int = Field(default=200, ge=100, le=599)
    expect_substring: str | None = None
    check_html: bool = False
    repeat: int = Field(default=3, ge=1, le=20)
    max_latency_ms: float = Field(default=1000.0, gt=0.0, le=30_000.0)

    @field_validator("url")
    @classmethod
    def _validate_loopback_url(cls, value: str) -> str:
        raw = value.strip()
        if "\\" in raw or any(ch in raw for ch in ("\x00", "\r", "\n")):
            raise ValueError("Service probe URL contains invalid characters.")
        parsed = urlsplit(raw)
        if parsed.scheme != "http":
            raise ValueError("Service probe URL must use 'http://' inside the isolated container.")
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError("Service probe URL must not contain userinfo credentials.")
        host = (parsed.hostname or "").lower()
        if host not in {"127.0.0.1", "localhost"}:
            raise ValueError(
                f"Non-loopback probe host {host!r} rejected; only 127.0.0.1/localhost allowed."
            )
        if parsed.port is None or not (1 <= parsed.port <= 65535):
            raise ValueError("Service probe URL must specify an explicit valid port.")
        return raw


class ServiceProbeOutcome(BaseModel):
    """Measured status, HTML sanity, and latency summary for one probe."""

    model_config = ConfigDict(extra="forbid")

    url: str
    ok: bool
    status_code: int | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    p95_ms: float | None = None
    latency_ok: bool = False
    html_ok: bool | None = None
    error: str | None = None


class ServiceVerificationResult(BaseModel):
    """Aggregate result of offline isolated HTTP service/UI verification."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: Literal[
        "PASSED",
        "FAILED",
        "EXECUTION_BLOCKED",
        "EXECUTION_UNAVAILABLE",
        "SECURITY_BLOCKED",
    ]
    approved: bool
    image_tag: str | None = None
    container_name: str | None = None
    probes: list[ServiceProbeOutcome] = Field(default_factory=list)
    cleanup_ok: bool = True
    error: str | None = None


def check_offline_html_markup(html: str, *, max_bytes: int = 1_000_000) -> tuple[bool, list[str]]:
    """Lightweight sanity check confirming non-empty offline HTML without CDN links."""
    issues: list[str] = []
    if not html or not html.strip():
        return False, ["empty_html"]
    if len(html.encode("utf-8", errors="replace")) > max_bytes:
        issues.append("html_exceeds_max_bytes")
    lower = html.lower()
    if "<!doctype html" not in lower and "<html" not in lower:
        issues.append("missing_html_root")
    if _BROKEN_TEMPLATE_RE.search(html):
        issues.append("unrendered_template_marker")
    if _EXTERNAL_CDN_RE.search(html):
        issues.append("external_http_asset_reference")
    return (not issues), issues


def _percentile_95(samples: list[float]) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _scan_snapshot_for_build_secrets(snapshot_dir: Path, extra_secrets: tuple[str, ...]) -> None:
    if _is_link_or_junction(snapshot_dir):
        raise ServiceVerificationError("Snapshot directory cannot be a symlink or junction.")
    resolved_root = snapshot_dir.resolve(strict=True)
    for entry in sorted(snapshot_dir.rglob("*")):
        if _is_link_or_junction(entry):
            raise ServiceVerificationError(
                f"Symlink or junction rejected in build context: {entry.name!r}."
            )
        resolved_entry = entry.resolve(strict=False)
        if not resolved_entry.is_relative_to(resolved_root):
            raise ServiceVerificationError(
                f"Entry escapes build context directory: {entry.name!r}."
            )
        rel_parts = entry.relative_to(snapshot_dir).parts
        rel_posix = entry.relative_to(snapshot_dir).as_posix()
        for part in rel_parts:
            normalized = part.rstrip(". ").lower()
            if (
                normalized in _FORBIDDEN_BUILD_FILES
                or normalized == ".env"
                or normalized.startswith(".env.")
            ):
                raise ServiceVerificationError(f"Forbidden file in build context: {entry.name!r}.")
        if is_blocked_relative_path(rel_posix):
            raise ServiceVerificationError(f"Forbidden path in build context: {entry.name!r}.")
        if entry.is_file():
            lower_name = entry.name.lower()
            if lower_name in _FORBIDDEN_CREDENTIAL_FILENAMES or lower_name.endswith(
                _FORBIDDEN_CREDENTIAL_SUFFIXES
            ):
                raise ServiceVerificationError(f"Forbidden credential file: {entry.name!r}.")
            if entry.stat().st_size > _MAX_SCAN_FILE_BYTES:
                raise ServiceVerificationError(
                    f"File exceeds build-context scan limit ({_MAX_SCAN_FILE_BYTES} bytes): "
                    f"{entry.name!r}."
                )
            text = entry.read_text(encoding="utf-8", errors="replace")
            assert_no_raw_secrets(text, known_secrets=extra_secrets)


def _build_probe_python_snippet(probe: ServiceProbeSpec) -> str:
    return (
        "import json, time, urllib.request\n"
        "class _NoRedirect(urllib.request.HTTPRedirectHandler):\n"
        "    def redirect_request(self, req, fp, code, msg, headers, newurl):\n"
        "        return None\n"
        "_opener = urllib.request.build_opener(_NoRedirect())\n"
        f"url = {probe.url!r}\n"
        f"method = {probe.method!r}\n"
        f"repeat = {probe.repeat!r}\n"
        "times = []\n"
        "status = None\n"
        "body = ''\n"
        "for _ in range(repeat):\n"
        "    req = urllib.request.Request(url, method=method)\n"
        "    t0 = time.perf_counter()\n"
        "    with _opener.open(req, timeout=5.0) as resp:\n"
        "        data = resp.read(200000)\n"
        "        status = resp.status\n"
        "    times.append((time.perf_counter() - t0) * 1000.0)\n"
        "    if not body:\n"
        "        body = data.decode('utf-8', errors='replace')\n"
        "print(json.dumps({'status': status, 'times_ms': times, 'body': body[:100000]}))\n"
    )


class ServiceContainerVerifier:
    """Runs offline --network=none CPU-only HTTP service/UI verification in Docker.

    Build-time and runtime isolation are strictly separated: untrusted candidate
    Dockerfile/Containerfile builds are blocked (SECURITY_BLOCKED) because no
    verified isolated build worker is configured. Passing --network=none alone
    does not isolate base-image pulls or all BuildKit build paths.
    """

    def __init__(
        self,
        *,
        policy: SandboxPolicy | None = None,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.policy = policy if policy is not None else SandboxPolicy()
        self._runner = runner
        self._extra_secrets = tuple(s for s in extra_secrets if s)

    def _run_cmd(
        self, argv: list[str], *, timeout: float = 60.0
    ) -> subprocess.CompletedProcess[bytes]:
        return self._runner(
            argv,
            capture_output=True,
            timeout=timeout,
            shell=False,
            env=_clean_host_env(),
        )

    def verify_service(
        self,
        *,
        run_id: str,
        snapshot_dir: Path,
        probes: Sequence[ServiceProbeSpec],
        start_command: Sequence[str] | None = None,
        base_image: str | None = None,
        startup_wait_seconds: float = 1.0,
        remove_image: bool = True,
        allow_audited_dockerfile: bool = False,
    ) -> ServiceVerificationResult:
        """Launch an isolated --network=none service container and execute loopback probes."""
        cleaned_id = run_id.strip().lower()
        if not _SAFE_RUN_ID_RE.fullmatch(cleaned_id):
            raise ServiceVerificationError(f"Invalid run_id {run_id!r}.")
        if not probes:
            raise ServiceVerificationError("At least one loopback ServiceProbeSpec is required.")

        if not self.policy.allow_execution:
            return ServiceVerificationResult(
                run_id=cleaned_id,
                status="EXECUTION_BLOCKED",
                approved=False,
                cleanup_ok=True,
                error="Sandbox execution is disabled (allow_execution=False).",
            )

        try:
            validate_policy(self.policy)
        except SandboxConfigError as exc:
            return ServiceVerificationResult(
                run_id=cleaned_id,
                status="SECURITY_BLOCKED",
                approved=False,
                cleanup_ok=True,
                error=sanitize_error_message(str(exc), secrets=self._extra_secrets)[:400],
            )

        if base_image is not None and (
            not base_image or base_image.startswith("-") or not _IMAGE_REF_RE.fullmatch(base_image)
        ):
            return ServiceVerificationResult(
                run_id=cleaned_id,
                status="SECURITY_BLOCKED",
                approved=False,
                cleanup_ok=True,
                error="Invalid base_image reference rejected.",
            )

        if start_command is not None and any("\x00" in str(part) for part in start_command):
            return ServiceVerificationResult(
                run_id=cleaned_id,
                status="SECURITY_BLOCKED",
                approved=False,
                cleanup_ok=True,
                error="start_command contains NUL byte.",
            )

        try:
            _scan_snapshot_for_build_secrets(snapshot_dir, self._extra_secrets)
        except Exception as exc:  # noqa: BLE001
            return ServiceVerificationResult(
                run_id=cleaned_id,
                status="SECURITY_BLOCKED",
                approved=False,
                cleanup_ok=True,
                error=sanitize_error_message(str(exc), secrets=self._extra_secrets)[:400],
            )

        suffix = uuid.uuid4().hex[:8]
        container_name = f"forgezero-svc-{cleaned_id}-{suffix}"
        image_tag: str | None = None

        built_image_tag: str | None = None
        if _has_candidate_dockerfile(snapshot_dir) and base_image is None:
            if not allow_audited_dockerfile:
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="SECURITY_BLOCKED",
                    approved=False,
                    cleanup_ok=True,
                    error=(
                        "Untrusted Dockerfile/Containerfile builds are blocked because no verified "
                        "isolated build worker is configured."
                    ),
                )
            df_path = snapshot_dir / "Dockerfile"
            if not df_path.is_file():
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="SECURITY_BLOCKED",
                    approved=False,
                    cleanup_ok=True,
                    error="Audited build requires a top-level Dockerfile.",
                )
            audit = audit_candidate_dockerfile(
                df_path.read_text(encoding="utf-8", errors="replace")
            )
            if not audit.passed:
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="SECURITY_BLOCKED",
                    approved=False,
                    cleanup_ok=True,
                    error=f"Dockerfile audit failed: {','.join(audit.issues)}"[:400],
                )
            image_tag = f"forgezero-svc-{cleaned_id}:{suffix}"
            build_cmd = [
                "docker",
                "build",
                "--pull=false",
                "--network=none",
                "-t",
                image_tag,
                str(snapshot_dir.resolve()),
            ]
            try:
                build_proc = self._run_cmd(build_cmd, timeout=120.0)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="EXECUTION_UNAVAILABLE",
                    approved=False,
                    image_tag=image_tag,
                    cleanup_ok=True,
                    error=sanitize_error_message(str(exc), secrets=self._extra_secrets)[:400],
                )
            if build_proc.returncode != 0:
                b_err = build_proc.stderr.decode("utf-8", errors="replace").strip()
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="FAILED",
                    approved=False,
                    image_tag=image_tag,
                    cleanup_ok=True,
                    error=sanitize_error_message(b_err, secrets=self._extra_secrets)[:600],
                )
            built_image_tag = image_tag
            run_image = image_tag
        else:
            run_image = base_image or self.policy.image

        docker_run = [
            "docker",
            "run",
            "-d",
            "--init",
            "--name",
            container_name,
            f"--platform={self.policy.platform}",
            f"--network={self.policy.network_mode}",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,nodev,size={self.policy.tmpfs_size_mb}m",  # noqa: S108
            "--user",
            self.policy.user,
            f"--cpus={self.policy.cpus}",
            f"--memory={self.policy.memory_mb}m",
            f"--memory-swap={self.policy.memory_mb}m",
            f"--pids-limit={self.policy.pids_limit}",
            "--security-opt=no-new-privileges:true",
            "--cap-drop=ALL",
            "-v",
            f"{snapshot_dir.resolve()}:/workspace:ro",
            "-w",
            "/workspace",
            run_image,
        ]
        if start_command:
            docker_run.extend(str(part) for part in start_command)

        cleanup_ok = True
        outcomes: list[ServiceProbeOutcome] = []
        try:
            try:
                start_proc = self._run_cmd(docker_run, timeout=30.0)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="EXECUTION_UNAVAILABLE",
                    approved=False,
                    image_tag=image_tag,
                    container_name=container_name,
                    cleanup_ok=True,
                    error=sanitize_error_message(str(exc), secrets=self._extra_secrets)[:400],
                )
            if start_proc.returncode != 0:
                err_txt = start_proc.stderr.decode("utf-8", errors="replace").strip()
                return ServiceVerificationResult(
                    run_id=cleaned_id,
                    status="FAILED",
                    approved=False,
                    image_tag=image_tag,
                    container_name=container_name,
                    cleanup_ok=True,
                    error=sanitize_error_message(err_txt, secrets=self._extra_secrets)[:600],
                )

            if startup_wait_seconds > 0:
                time.sleep(min(startup_wait_seconds, 10.0))

            for probe in probes:
                snippet = _build_probe_python_snippet(probe)
                try:
                    probe_proc = self._run_cmd(
                        ["docker", "exec", container_name, "python", "-c", snippet],
                        timeout=20.0,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    outcomes.append(
                        ServiceProbeOutcome(
                            url=probe.url,
                            ok=False,
                            error=sanitize_error_message(
                                f"probe_exec_error:{type(exc).__name__}",
                                secrets=self._extra_secrets,
                            )[:300],
                        )
                    )
                    continue
                if probe_proc.returncode != 0:
                    err_txt = probe_proc.stderr.decode("utf-8", errors="replace").strip()
                    outcomes.append(
                        ServiceProbeOutcome(
                            url=probe.url,
                            ok=False,
                            error=sanitize_error_message(err_txt, secrets=self._extra_secrets)[
                                :300
                            ],
                        )
                    )
                    continue
                try:
                    payload = json.loads(probe_proc.stdout.decode("utf-8", errors="replace"))
                    status_code = int(payload["status"])
                    times = [float(x) for x in payload["times_ms"]]
                    body = str(payload.get("body", ""))
                except (KeyError, ValueError, json.JSONDecodeError) as exc:
                    err_clean = sanitize_error_message(
                        f"parse_error:{exc}", secrets=self._extra_secrets
                    )[:240]
                    outcomes.append(ServiceProbeOutcome(url=probe.url, ok=False, error=err_clean))
                    continue

                min_ms = round(min(times), 3) if times else 0.0
                max_ms = round(max(times), 3) if times else 0.0
                p95_ms = _percentile_95(times)
                latency_ok = p95_ms <= probe.max_latency_ms
                status_ok = status_code == probe.expected_status
                sub_ok = (probe.expect_substring in body) if probe.expect_substring else True
                html_ok: bool | None = None
                html_issues: list[str] = []
                if probe.check_html:
                    html_ok, html_issues = check_offline_html_markup(body)

                ok = status_ok and sub_ok and latency_ok and (html_ok is not False)
                err_msg = None
                if not ok:
                    reasons: list[str] = []
                    if not status_ok:
                        reasons.append(f"status={status_code}!=expected={probe.expected_status}")
                    if not sub_ok:
                        reasons.append("missing_expected_substring")
                    if not latency_ok:
                        reasons.append(f"p95_ms={p95_ms}>{probe.max_latency_ms}")
                    if html_ok is False:
                        reasons.extend(html_issues)
                    err_msg = ";".join(reasons)

                outcomes.append(
                    ServiceProbeOutcome(
                        url=probe.url,
                        ok=ok,
                        status_code=status_code,
                        min_ms=min_ms,
                        max_ms=max_ms,
                        p95_ms=p95_ms,
                        latency_ok=latency_ok,
                        html_ok=html_ok,
                        error=err_msg,
                    )
                )
        finally:
            try:
                rm_proc = self._run_cmd(["docker", "rm", "-f", container_name], timeout=15.0)
                if rm_proc.returncode != 0:
                    cleanup_ok = False
            except (OSError, subprocess.TimeoutExpired):
                cleanup_ok = False
            if built_image_tag is not None and remove_image:
                try:
                    self._run_cmd(["docker", "rmi", "-f", built_image_tag], timeout=15.0)
                except (OSError, subprocess.TimeoutExpired):
                    cleanup_ok = False

        all_ok = bool(outcomes) and all(o.ok for o in outcomes) and cleanup_ok
        return ServiceVerificationResult(
            run_id=cleaned_id,
            status="PASSED" if all_ok else "FAILED",
            approved=all_ok,
            image_tag=image_tag,
            container_name=container_name,
            probes=outcomes,
            cleanup_ok=cleanup_ok,
        )
