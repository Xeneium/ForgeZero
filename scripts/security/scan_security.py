"""Reusable zero-echo secret, credential-file, PII/path, and AST SAST scanner."""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import _atomic_write_text

_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "your_groq_api_key_here",
    "your_band_user_api_key_here",
    "synthetic_",
    "canary_",
    "redacted",
    "not_a_real_key",
    "placeholder",
    "changeme",
    "<",
    ">",
)

_CREDENTIAL_FILE_RE = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?!\.example$)(?:\..+)?$"
    r"|.*\.secrets?\.json$"
    r"|.*credential.*\.json$"
    r"|serviceaccountkey\.json$"
    r"|service-account.*\.json$"
    r"|.*\.(?:pem|key|p12|pfx|jks|kdbx|dpapi|ovpn|db)$"
    r"|.*\.sqlite.*$"
    r"|id_rsa.*$"
    r"|id_ed25519.*$"
    r"|.*token.*\.json$"
    r"|\.docker/config\.json$"
    r"|\.netrc$"
    r"|\.pypirc$"
    r"|\.npmrc$"
    r")",
    re.IGNORECASE,
)

# (rule_id, severity, prefix_label, compiled_regex)
_SECRET_RULES: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    ("SEC_GROQ_KEY", "CRITICAL", "gsk", re.compile(r"\bgsk_[A-Za-z0-9_-]{20,}\b")),
    (
        "SEC_PROVIDER_SK_KEY",
        "CRITICAL",
        "sk",
        re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"),
    ),
    ("SEC_GOOGLE_API_KEY", "CRITICAL", "AIza", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("SEC_AWS_ACCESS_KEY", "CRITICAL", "AKIA", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "SEC_GITHUB_TOKEN",
        "CRITICAL",
        "gh",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    ),
    ("SEC_SLACK_TOKEN", "HIGH", "xox", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("SEC_HF_TOKEN", "CRITICAL", "hf", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    (
        "SEC_PRIVATE_KEY_HEADER",
        "CRITICAL",
        "pem",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    ),
    (
        "SEC_JWT_TOKEN",
        "HIGH",
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    ),
    (
        "SEC_BEARER_HEADER",
        "HIGH",
        "bearer",
        re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._~+/-]{16,}", re.IGNORECASE),
    ),
    (
        "SEC_ASSIGNED_SECRET",
        "HIGH",
        "assign",
        re.compile(
            r"(?:GROQ_API_KEY|BAND_USER_API_KEY|api_key|secret_key|access_token|"
            r"private_key|password)\s*[:=]\s*['\"]?([^'\"\s#]{12,})",
            re.IGNORECASE,
        ),
    ),
    (
        "SEC_URL_BASIC_AUTH",
        "HIGH",
        "url_auth",
        re.compile(r"https?://[^/\s:@]+:[^/\s:@]+@"),
    ),
    (
        "SEC_QUERY_TOKEN",
        "HIGH",
        "query",
        re.compile(
            r"[?&](?:api_key|token|key|secret|access_token)=([A-Za-z0-9._-]{12,})",
            re.IGNORECASE,
        ),
    ),
)

_PII_PATH_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("PATH_WIN_USERS_BS", "MEDIUM", re.compile(r"C:\\Users\\", re.IGNORECASE)),
    ("PATH_WIN_USERS_FS", "MEDIUM", re.compile(r"C:/Users/", re.IGNORECASE)),
    ("PATH_FILE_URI_WIN", "MEDIUM", re.compile(r"file:///C:/", re.IGNORECASE)),
    ("PATH_WORKSPACE_ABS", "MEDIUM", re.compile(r"C:\\Sa" + r"bareesh", re.IGNORECASE)),
    (
        "PATH_LOCAL_USERNAME",
        "LOW",
        re.compile(r"sa" + r"kth", re.IGNORECASE),
    ),
)

_HIGH_ENTROPY_ASSIGN_RE = re.compile(
    r"(?P<name>[A-Za-z0-9_]*(?:key|token|secret|auth|passwd|pwd)[A-Za-z0-9_]*)"
    r"\s*[:=]\s*['\"](?P<val>[A-Za-z0-9+/=_-]{32,})['\"]",
    re.IGNORECASE,
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_REVIEWED_HASH_NAME_RE = re.compile(r"(?:sha256|digest|hash|commit|checksum)", re.IGNORECASE)

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".venv",
        ".uv_cache",
        ".pytest_tmp",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        ".serena",
        "tmp",
    }
)

_SEVERITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
_MAX_FILE_BYTES = 2_000_000
_MAX_HISTORY_DIFF_BYTES = 20_000_000


def _is_placeholder(matched_text: str) -> bool:
    lower = matched_text.lower()
    return any(marker in lower for marker in _PLACEHOLDER_MARKERS)


def _redacted_placeholder(prefix_label: str, length: int) -> str:
    return f"{prefix_label}_<redacted:len={length}>"


def _scrubbed_git_env() -> dict[str, str]:
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP")
    env = {k: v for k in allowed if (v := os.environ.get(k)) is not None}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git_safe_args() -> list[str]:
    return [
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "protocol.file.allow=never",
        "-c",
        "core.symlinks=false",
    ]


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _mask_allowed_handles(line: str, allowed_public_handles: tuple[str, ...]) -> str:
    if not allowed_public_handles:
        return line
    masked = line
    for handle in allowed_public_handles:
        clean = handle.strip()
        if clean:
            masked = re.sub(re.escape(clean), "<ALLOWED_HANDLE>", masked, flags=re.IGNORECASE)
    return masked


def _scan_text_lines(
    text: str,
    *,
    rel_path: str,
    commit_sha: str | None = None,
    check_pii_paths: bool = False,
    allowed_public_handles: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule_id, severity, prefix, pat in _SECRET_RULES:
            for match in pat.finditer(line):
                raw = match.group(1) if match.lastindex else match.group(0)
                if _is_placeholder(match.group(0)) or _is_placeholder(raw):
                    continue
                if rule_id == "SEC_ASSIGNED_SECRET":
                    # Avoid code identifiers/expressions like api_key=self.config... or env lookups
                    if any(tok in raw for tok in ("(", ")", "[", "]", ".", "{", "}", "os.environ")):
                        continue
                    if raw.upper().startswith(("TRUE", "FALSE", "NONE")):
                        continue
                    if raw.lower().startswith(("present=", "format_issue=")):
                        continue
                findings.append(
                    {
                        "file_path": rel_path,
                        "line_number": lineno,
                        "commit_sha": commit_sha,
                        "rule_id": rule_id,
                        "severity": severity,
                        "redacted": _redacted_placeholder(prefix, len(raw)),
                    }
                )
        for he_match in _HIGH_ENTROPY_ASSIGN_RE.finditer(line):
            var_name = he_match.group("name")
            val = he_match.group("val")
            if _is_placeholder(val):
                continue
            if _SHA256_HEX_RE.fullmatch(val) and _REVIEWED_HASH_NAME_RE.search(var_name):
                findings.append(
                    {
                        "file_path": rel_path,
                        "line_number": lineno,
                        "commit_sha": commit_sha,
                        "rule_id": "SEC_REVIEWED_SHA256_HEX",
                        "severity": "LOW",
                        "status": "reviewed_hash",
                        "redacted": f"sha256_hex_<redacted:len={len(val)}>",
                    }
                )
                continue
            entropy = _shannon_entropy(val)
            is_hex = bool(re.fullmatch(r"[0-9a-f]+", val, re.IGNORECASE))
            if (is_hex and entropy >= 3.4) or (not is_hex and entropy >= 4.0):
                findings.append(
                    {
                        "file_path": rel_path,
                        "line_number": lineno,
                        "commit_sha": commit_sha,
                        "rule_id": "SEC_HIGH_ENTROPY_TOKEN",
                        "severity": "MEDIUM",
                        "redacted": f"entropy_<redacted:len={len(val)},H={entropy:.2f}>",
                    }
                )
        if check_pii_paths:
            pii_line = _mask_allowed_handles(line, allowed_public_handles)
            for rule_id, severity, pat in _PII_PATH_RULES:
                for match in pat.finditer(pii_line):
                    findings.append(
                        {
                            "file_path": rel_path,
                            "line_number": lineno,
                            "commit_sha": commit_sha,
                            "rule_id": rule_id,
                            "severity": severity,
                            "redacted": f"{rule_id}_<redacted:len={len(match.group(0))}>",
                        }
                    )
    return findings


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample[:4096]


def scan_working_tree(
    workspace_root: Path,
    *,
    target_rel: str | None = None,
    include_forgezero_outputs: bool = True,
    allowed_public_handles: Iterable[str] = (),
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Scan working tree, tracked files, and non-secret .forgezero/ output dirs (zero-echo)."""
    root = workspace_root.resolve(strict=False)
    handles = tuple(h.strip() for h in allowed_public_handles if h and h.strip())
    findings: list[dict[str, Any]] = []
    files_scanned = 0
    files_skipped_binary = 0
    files_skipped_large = 0

    scan_roots: list[Path] = []
    if target_rel:
        scan_roots.append(resolve_workspace_path(target_rel, root))
    else:
        for rel in (
            "src",
            "tests",
            "scripts",
            "docker",
            "docs",
            "security-audit",
            ".env.example",
            "LICENSE",
            "README.md",
            "pyproject.toml",
            "uv.lock",
            "AGENTS.md",
            "main.py",
        ):
            cand = root / rel
            if cand.exists():
                scan_roots.append(cand)
        for root_entry in sorted(root.iterdir()):
            if (
                root_entry.is_file()
                and not root_entry.is_symlink()
                and root_entry.name.lower() != ".env"
                and _CREDENTIAL_FILE_RE.search(root_entry.name)
            ):
                findings.append(
                    {
                        "file_path": root_entry.name,
                        "line_number": 0,
                        "commit_sha": None,
                        "rule_id": "CRED_FILE_PRESENT",
                        "severity": "HIGH",
                        "redacted": "file_<redacted>",
                    }
                )
        if include_forgezero_outputs:
            for rel in (
                "reports",
                "logs",
                "releases",
                "official_run",
                "submission_package",
                "public_repo_ready",
            ):
                cand = root / ".forgezero" / rel
                if cand.is_dir():
                    scan_roots.append(cand)

    skipped_binaries_list: list[dict[str, Any]] = []
    visited: set[Path] = set()
    for base in scan_roots:
        candidates = [base] if base.is_file() else sorted(base.rglob("*"))
        for item in candidates:
            if not item.is_file() or item.is_symlink():
                continue
            resolved = item.resolve(strict=False)
            if not resolved.is_relative_to(root) or resolved in visited:
                continue
            visited.add(resolved)
            rel_posix = resolved.relative_to(root).as_posix()
            parts = resolved.relative_to(root).parts
            if any(p in _SKIP_DIR_NAMES for p in parts):
                continue
            if ".forgezero/band/secrets" in rel_posix.lower():
                continue
            if rel_posix.lower() == ".env":
                continue

            if _CREDENTIAL_FILE_RE.search(rel_posix):
                # Do not read secret file contents; report path only
                if rel_posix.startswith(
                    ".forgezero/submission_package/"
                ) or not rel_posix.startswith(".forgezero/"):
                    findings.append(
                        {
                            "file_path": rel_posix,
                            "line_number": 0,
                            "commit_sha": None,
                            "rule_id": "CRED_FILE_PRESENT",
                            "severity": "HIGH",
                            "redacted": "file_<redacted>",
                        }
                    )
                    continue

            try:
                size = resolved.stat().st_size
            except OSError:
                continue
            if size > _MAX_FILE_BYTES:
                files_skipped_large += 1
                continue
            try:
                raw = resolved.read_bytes()
            except OSError:
                continue
            if _is_binary_bytes(raw):
                files_skipped_binary += 1
                skipped_binaries_list.append({"file_path": rel_posix, "size_bytes": size})
                continue

            text = raw.decode("utf-8", errors="replace")
            files_scanned += 1
            check_pii = (
                rel_posix.startswith(
                    (
                        "src/",
                        "scripts/",
                        "docs/",
                        "security-audit/",
                        ".forgezero/submission_package/",
                        ".forgezero/public_repo_ready/",
                    )
                )
                and rel_posix != "scripts/security/scan_security.py"
            )
            if rel_posix == "scripts/security/scan_security.py":
                continue
            findings.extend(
                _scan_text_lines(
                    text,
                    rel_path=rel_posix,
                    check_pii_paths=check_pii,
                    allowed_public_handles=handles,
                )
            )

    # Check git ls-files for tracked credential-looking filenames
    tracked_cred_hits = _check_tracked_credential_files(root)
    findings.extend(tracked_cred_hits)

    stats = {
        "files_scanned": files_scanned,
        "files_skipped_binary": files_skipped_binary,
        "files_skipped_large": files_skipped_large,
        "skipped_binaries_list": skipped_binaries_list,
    }
    return findings, stats


def _check_tracked_credential_files(workspace_root: Path) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    if not (workspace_root / ".git").exists():
        return hits
    try:
        proc = subprocess.run(
            ["git", *_git_safe_args(), "ls-files"],
            cwd=workspace_root,
            capture_output=True,
            timeout=10.0,
            shell=False,
            env=_scrubbed_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return hits
    if proc.returncode != 0:
        return hits
    for raw_line in (proc.stdout or b"").decode("utf-8", errors="replace").splitlines():
        norm = raw_line.strip().replace("\\", "/")
        if norm and _CREDENTIAL_FILE_RE.search(norm):
            hits.append(
                {
                    "file_path": norm,
                    "line_number": 0,
                    "commit_sha": None,
                    "rule_id": "CRED_FILE_TRACKED",
                    "severity": "CRITICAL",
                    "redacted": "tracked_file_<redacted>",
                }
            )
    return hits


def scan_git_history(workspace_root: Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Scan all Git refs (commit messages + diffs) with zero secret echo."""
    root = workspace_root.resolve(strict=False)
    findings: list[dict[str, Any]] = []
    if not (root / ".git").exists():
        return findings, {"commits_scanned": 0, "diff_bytes_scanned": 0, "truncated": 0}

    try:
        rev_proc = subprocess.run(
            ["git", *_git_safe_args(), "rev-list", "--all"],
            cwd=root,
            capture_output=True,
            timeout=15.0,
            shell=False,
            env=_scrubbed_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return findings, {"commits_scanned": 0, "diff_bytes_scanned": 0, "truncated": 1}

    shas = [
        line.strip()
        for line in (rev_proc.stdout or b"").decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    total_bytes = 0
    truncated = 0

    for sha in shas:
        try:
            proc = subprocess.run(
                [
                    "git",
                    *_git_safe_args(),
                    "log",
                    "-1",
                    "--no-color",
                    "-p",
                    sha,
                ],
                cwd=root,
                capture_output=True,
                timeout=20.0,
                shell=False,
                env=_scrubbed_git_env(),
            )
        except (OSError, subprocess.TimeoutExpired):
            truncated = 1
            continue
        raw = proc.stdout or b""
        if len(raw) > _MAX_HISTORY_DIFF_BYTES:
            raw = raw[:_MAX_HISTORY_DIFF_BYTES]
            truncated = 1
        total_bytes += len(raw)
        diff_text = raw.decode("utf-8", errors="replace")

        current_file = "<commit_message>"
        line_in_file = 0
        for line in diff_text.splitlines():
            if line.startswith("+++ b/"):
                current_file = line[6:].strip()
                line_in_file = 0
                if _CREDENTIAL_FILE_RE.search(current_file):
                    findings.append(
                        {
                            "file_path": current_file,
                            "line_number": 0,
                            "commit_sha": sha[:12],
                            "rule_id": "CRED_FILE_IN_HISTORY",
                            "severity": "CRITICAL",
                            "redacted": "history_file_<redacted>",
                        }
                    )
                continue
            if line.startswith("@@ "):
                m = re.search(r"\+(\d+)", line)
                line_in_file = int(m.group(1)) - 1 if m else 0
                continue
            if line.startswith("+") and not line.startswith("+++"):
                line_in_file += 1
                hits = _scan_text_lines(
                    line[1:],
                    rel_path=current_file,
                    commit_sha=sha[:12],
                    check_pii_paths=False,
                )
                for h in hits:
                    h["line_number"] = line_in_file
                    findings.append(h)
            elif not line.startswith("-") and current_file == "<commit_message>":
                line_in_file += 1
                hits = _scan_text_lines(
                    line,
                    rel_path=current_file,
                    commit_sha=sha[:12],
                    check_pii_paths=False,
                )
                for h in hits:
                    h["line_number"] = line_in_file
                    findings.append(h)
            elif not line.startswith("-"):
                line_in_file += 1

    return findings, {
        "commits_scanned": len(shas),
        "diff_bytes_scanned": total_bytes,
        "truncated": truncated,
    }


def run_ast_sast(workspace_root: Path) -> list[dict[str, Any]]:
    """Run targeted stdlib AST security checks across src/ and scripts/."""
    root = workspace_root.resolve(strict=False)
    findings: list[dict[str, Any]] = []
    dangerous_calls = {
        "eval": ("AST_EVAL", "HIGH"),
        "exec": ("AST_EXEC", "HIGH"),
        "compile": ("AST_COMPILE", "MEDIUM"),
    }
    for folder in ("src", "scripts"):
        base = root / folder
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            rel = py_file.relative_to(root).as_posix()
            try:
                source = py_file.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=rel)
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                lineno = getattr(node, "lineno", 0)
                if isinstance(node.func, ast.Name) and node.func.id in dangerous_calls:
                    rule_id, sev = dangerous_calls[node.func.id]
                    findings.append(
                        {
                            "file_path": rel,
                            "line_number": lineno,
                            "commit_sha": None,
                            "rule_id": rule_id,
                            "severity": sev,
                            "redacted": f"{node.func.id}()",
                        }
                    )
                if isinstance(node.func, ast.Name) and node.func.id in {"print", "dict"}:
                    for arg in node.args:
                        if (
                            isinstance(arg, ast.Attribute)
                            and arg.attr == "environ"
                            and isinstance(arg.value, ast.Name)
                            and arg.value.id == "os"
                        ):
                            findings.append(
                                {
                                    "file_path": rel,
                                    "line_number": lineno,
                                    "commit_sha": None,
                                    "rule_id": "AST_ENV_DUMP",
                                    "severity": "HIGH",
                                    "redacted": f"{node.func.id}(os.environ)",
                                }
                            )
                elif isinstance(node.func, ast.Attribute):
                    attr = node.func.attr
                    owner = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
                    if owner in {"pickle", "marshal"} and attr in {"load", "loads"}:
                        findings.append(
                            {
                                "file_path": rel,
                                "line_number": lineno,
                                "commit_sha": None,
                                "rule_id": "AST_UNSAFE_DESERIALIZE",
                                "severity": "HIGH",
                                "redacted": f"{owner}.{attr}()",
                            }
                        )
                    if owner == "yaml" and attr == "load":
                        findings.append(
                            {
                                "file_path": rel,
                                "line_number": lineno,
                                "commit_sha": None,
                                "rule_id": "AST_YAML_LOAD",
                                "severity": "HIGH",
                                "redacted": "yaml.load()",
                            }
                        )
                    if owner == "tempfile" and attr == "mktemp":
                        findings.append(
                            {
                                "file_path": rel,
                                "line_number": lineno,
                                "commit_sha": None,
                                "rule_id": "AST_TEMPFILE_MKTEMP",
                                "severity": "MEDIUM",
                                "redacted": "tempfile.mktemp()",
                            }
                        )
                    if owner == "subprocess" and attr in {"run", "Popen", "call", "check_output"}:
                        if attr != "Popen" and not any(kw.arg == "timeout" for kw in node.keywords):
                            findings.append(
                                {
                                    "file_path": rel,
                                    "line_number": lineno,
                                    "commit_sha": None,
                                    "rule_id": "AST_SUBPROCESS_NO_TIMEOUT",
                                    "severity": "MEDIUM",
                                    "redacted": f"subprocess.{attr}_no_timeout",
                                }
                            )
                        for kw in node.keywords:
                            if (
                                kw.arg == "shell"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is True
                            ):
                                findings.append(
                                    {
                                        "file_path": rel,
                                        "line_number": lineno,
                                        "commit_sha": None,
                                        "rule_id": "AST_SUBPROCESS_SHELL_TRUE",
                                        "severity": "HIGH",
                                        "redacted": "shell=True",
                                    }
                                )
                            if (
                                kw.arg == "verify"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is False
                            ):
                                findings.append(
                                    {
                                        "file_path": rel,
                                        "line_number": lineno,
                                        "commit_sha": None,
                                        "rule_id": "AST_TLS_VERIFY_FALSE",
                                        "severity": "HIGH",
                                        "redacted": "verify=False",
                                    }
                                )
                    if attr in {"extract", "extractall"}:
                        findings.append(
                            {
                                "file_path": rel,
                                "line_number": lineno,
                                "commit_sha": None,
                                "rule_id": "AST_ARCHIVE_EXTRACT",
                                "severity": "MEDIUM",
                                "redacted": f".{attr}()",
                            }
                        )
                    if owner == "random" and attr in {"random", "randint", "choice", "uniform"}:
                        findings.append(
                            {
                                "file_path": rel,
                                "line_number": lineno,
                                "commit_sha": None,
                                "rule_id": "AST_INSECURE_RANDOM",
                                "severity": "LOW",
                                "redacted": f"random.{attr}()",
                            }
                        )
                    if attr in {"Client", "AsyncClient", "get", "post"}:
                        for kw in node.keywords:
                            if (
                                kw.arg == "verify"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is False
                            ):
                                findings.append(
                                    {
                                        "file_path": rel,
                                        "line_number": lineno,
                                        "commit_sha": None,
                                        "rule_id": "AST_TLS_VERIFY_FALSE",
                                        "severity": "HIGH",
                                        "redacted": "verify=False",
                                    }
                                )
                            if (
                                kw.arg == "follow_redirects"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is True
                            ):
                                findings.append(
                                    {
                                        "file_path": rel,
                                        "line_number": lineno,
                                        "commit_sha": None,
                                        "rule_id": "AST_FOLLOW_REDIRECTS_TRUE",
                                        "severity": "MEDIUM",
                                        "redacted": "follow_redirects=True",
                                    }
                                )
                    if attr == "execute" and node.args:
                        arg0 = node.args[0]
                        if isinstance(arg0, ast.JoinedStr) or (
                            isinstance(arg0, ast.BinOp) and isinstance(arg0.op, (ast.Add, ast.Mod))
                        ):
                            findings.append(
                                {
                                    "file_path": rel,
                                    "line_number": lineno,
                                    "commit_sha": None,
                                    "rule_id": "AST_SQL_FORMATTED",
                                    "severity": "HIGH",
                                    "redacted": "dynamic_sql_execute()",
                                }
                            )
    return findings


def _should_fail(findings: Iterable[dict[str, Any]], fail_on: str) -> bool:
    if fail_on == "any":
        return any(True for _ in findings)
    threshold = _SEVERITY_RANK.get(fail_on.upper(), 3)
    return any(_SEVERITY_RANK.get(str(f.get("severity")), 0) >= threshold for f in findings)


def run_security_scan(
    *,
    workspace_root: Path,
    mode: str = "all",
    target_rel: str | None = None,
    fail_on: str = "high",
    include_ast: bool = True,
    allowed_public_handles: Iterable[str] = (),
    strict_all: bool = False,
) -> dict[str, Any]:
    """Run requested scan modes and return a strictly zero-echo report."""
    findings: list[dict[str, Any]] = []
    wt_stats: dict[str, int] = {}
    hist_stats: dict[str, int] = {}

    if mode in {"working-tree", "all"}:
        wt_findings, wt_stats = scan_working_tree(
            workspace_root,
            target_rel=target_rel,
            allowed_public_handles=allowed_public_handles,
        )
        findings.extend(wt_findings)
    if mode in {"git-history", "all"} and target_rel is None:
        h_findings, hist_stats = scan_git_history(workspace_root)
        findings.extend(h_findings)
    if include_ast and mode in {"working-tree", "all"} and target_rel is None:
        findings.extend(run_ast_sast(workspace_root))

    counts: dict[str, int] = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    real_secret_findings = 0
    synthetic_test_fixtures = 0
    scanner_rule_definitions = 0
    doc_pattern_references = 0
    for f in findings:
        sev = str(f.get("severity", "LOW"))
        counts[sev] = counts.get(sev, 0) + 1
        fp = str(f.get("file_path", ""))
        rid = str(f.get("rule_id", ""))
        if rid == "SEC_REVIEWED_SHA256_HEX" or rid.startswith("AST_"):
            continue
        if fp.startswith("tests/"):
            synthetic_test_fixtures += 1
        elif fp == "src/forgezero/submission/validator.py" and rid.startswith("PATH_"):
            scanner_rule_definitions += 1
        elif fp.startswith(("docs/", "security-audit/")) and rid.startswith("PATH_"):
            doc_pattern_references += 1
        elif rid.startswith(("SEC_", "CRED_")):
            real_secret_findings += 1

    non_test_critical_or_high = any(
        f.get("severity") in {"CRITICAL", "HIGH"}
        and not str(f.get("file_path", "")).startswith("tests/")
        and str(f.get("rule_id", "")).startswith(("SEC_", "CRED_"))
        for f in findings
    )
    tracked_cred_count = sum(
        1 for f in findings if str(f.get("rule_id", "")) == "CRED_FILE_TRACKED"
    )
    if strict_all:
        failed = bool(findings)
    else:
        failed = (
            real_secret_findings > 0
            or tracked_cred_count > 0
            or non_test_critical_or_high
            or _should_fail(
                [
                    f
                    for f in findings
                    if not str(f.get("file_path", "")).startswith("tests/")
                    and not (
                        str(f.get("file_path", "")) == "src/forgezero/submission/validator.py"
                        and str(f.get("rule_id", "")).startswith("PATH_")
                    )
                ],
                fail_on,
            )
        )
    return {
        "phase": "SECURITY_AUDIT",
        "tool": "scan_security",
        "mode": mode,
        "fail_on": fail_on,
        "strict_all": strict_all,
        "status": "FINDINGS_BLOCKED" if failed else ("PASS_WITH_FINDINGS" if findings else "CLEAN"),
        "zero_echo": True,
        "rotation_banner": (
            "CRITICAL — ROTATION REQUIRED (USER ACTION)" if non_test_critical_or_high else None
        ),
        "real_secret_findings": real_secret_findings,
        "tracked_credential_files": tracked_cred_count,
        "synthetic_test_fixtures": synthetic_test_fixtures,
        "scanner_rule_definitions": scanner_rule_definitions,
        "doc_pattern_references": doc_pattern_references,
        "working_tree_stats": wt_stats,
        "git_history_stats": hist_stats,
        "counts_by_severity": counts,
        "total_findings": len(findings),
        "findings": findings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="ForgeZero zero-echo security scanner.")
    parser.add_argument(
        "--mode",
        choices=("working-tree", "git-history", "all"),
        default="all",
    )
    parser.add_argument("--target", default=None)
    parser.add_argument("--json-report", default=None)
    parser.add_argument("--fail-on", choices=("high", "medium", "any"), default="high")
    parser.add_argument("--allowed-public-handle", action="append", default=[])
    parser.add_argument(
        "--strict-all",
        action="store_true",
        help="Exit non-zero if any finding (including synthetic test fixtures) is reported.",
    )
    parser.add_argument("--install-hook", action="store_true", help="Disabled unless explicit.")
    args = parser.parse_args()

    if args.install_hook:
        print("Refusing automatic hook installation; install manually if desired.")
        return 2

    root = Path.cwd().resolve()
    report = run_security_scan(
        workspace_root=root,
        mode=args.mode,
        target_rel=args.target,
        fail_on=args.fail_on,
        allowed_public_handles=args.allowed_public_handle,
        strict_all=args.strict_all,
    )
    serialized = json.dumps(report, indent=2) + "\n"
    if args.json_report:
        out_path = resolve_workspace_path(args.json_report, root)
        _atomic_write_text(out_path, serialized, root)

    print(serialized)
    return 1 if report["status"] == "FINDINGS_BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
