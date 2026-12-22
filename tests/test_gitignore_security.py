"""Security regression tests for .gitignore rules, .env.example, and tracked files."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

_FORBIDDEN_TRACKED_RE = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?!\.example$)(?:\..+)?$"
    r"|\.forgezero/"
    r"|\.sentinel_tests/"
    r"|.*\.secrets?\.json$"
    r"|.*credential.*\.json$"
    r"|.*token.*\.json$"
    r"|.*\.(?:pem|key|p12|pfx|jks|kdbx|dpapi|ovpn|db|sqlite.*)$"
    r"|id_rsa.*$"
    r"|id_ed25519.*$"
    r"|\.docker/config\.json$"
    r"|\.netrc$"
    r"|\.pypirc$"
    r"|\.npmrc$"
    r")",
    re.IGNORECASE,
)


def _git_check_ignore(rel_path: str) -> bool:
    proc = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", "--", rel_path],
        cwd=REPO_ROOT,
        capture_output=True,
        timeout=5.0,
        shell=False,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(
            f"git check-ignore failed ({proc.returncode}) for {rel_path}: "
            f"{proc.stderr.decode('utf-8', errors='replace')}"
        )
    return proc.returncode == 0


@pytest.mark.parametrize(
    "rel_path",
    [
        ".env",
        ".env.local",
        ".env.production",
        "prod.env",
        ".envrc",
        "app.secret",
        "app.secrets",
        "auth.json",
        "cookies.txt",
        "session.cookies",
        ".forgezero/band/secrets/test.secret.json",
        ".forgezero/logs/run.jsonl",
        ".forgezero/submission_package/README.md",
        ".forgezero/public_repo_ready/README.md",
        ".forgezero/official_run/exposure-2026/result/app.py",
        "harness-out/report.json",
        "foo.pem",
        "foo.key",
        "foo.asc",
        "foo.gpg",
        "foo.rsa",
        "foo.ppk",
        "foo.csr",
        "foo.crt",
        "foo.der",
        "foo.p12",
        "foo.pfx",
        "foo.jks",
        "foo.truststore",
        "foo.kdbx",
        "foo.ovpn",
        "terraform.tfvars",
        "terraform.tfstate",
        "terraform.tfstate.backup",
        "kubeconfig",
        ".aws/credentials",
        ".gcp/key.json",
        "id_rsa",
        "id_rsa.pub",
        "id_ed25519_work",
        "credentials.json",
        "oauth_credentials.json",
        "api_token.json",
        "my.secrets.json",
        ".docker/config.json",
        ".netrc",
        ".pypirc",
        ".npmrc",
        "dedup.db",
        "dedup.db-wal",
        "dedup.sqlite3",
        ".uv_cache/x",
        ".pytest_tmp/x",
        ".ruff_cache/x",
        ".sentinel_tests/test_a.py",
        "playwright-report/index.html",
        "test-results/out.png",
        ".playwright/cache",
        "blob-report/data.zip",
        "trace.har",
        "run.trace",
        "src/__pycache__/x.pyc",
        "wheels/pkg.whl",
        "archive.tar",
        "release.tar.gz",
        "backup.zip",
        "dump.7z",
        "patch.orig",
        "patch.rej",
        "run.jsonl",
        "server.pid",
        "audit_reqs.txt",
        "gl_git.json",
        ".vscode/settings.json",
        ".idea/workspace.xml",
        ".cursor/rules",
        ".claude/settings.json",
        ".codex/config.toml",
        ".windsurf/config.json",
        "project.code-workspace",
        "mod.iml",
        "app.suo",
        "app.user",
        "Thumbs.db",
        "ehthumbs.db",
        "Desktop.ini",
        "shortcut.lnk",
        "python.stackdump",
        "app.crash",
        ".DS_Store",
    ],
)
def test_gitignore_blocks_sensitive_and_runtime_paths(rel_path: str) -> None:
    """Sensitive, credential, cache, archive, and IDE paths must be ignored by Git."""
    assert _git_check_ignore(rel_path) is True, f"Expected ignored path: {rel_path}"


@pytest.mark.parametrize(
    "rel_path",
    [
        ".env.example",
        ".python-version",
        "pyproject.toml",
        "uv.lock",
        "LICENSE",
        "src/forgezero/__init__.py",
        "tests/test_foundation.py",
        "docker/sandbox/Dockerfile",
        "docs/PHASE_0_PROJECT_FOUNDATION.md",
        "docs/SECURITY_AUDIT_HARDENING.md",
    ],
)
def test_gitignore_allows_legitimate_project_paths(rel_path: str) -> None:
    """Core source, config, lockfile, Docker, and docs paths must remain trackable."""
    assert _git_check_ignore(rel_path) is False, f"Unexpectedly ignored path: {rel_path}"


def test_env_example_has_placeholders_only() -> None:
    """.env.example must contain only placeholder values and no real secret prefixes."""
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "GROQ_API_KEY=your_groq_api_key_here" in text
    assert "BAND_USER_API_KEY=your_band_user_api_key_here" in text
    for prefix in ("gsk_", "sk-", "AKIA", "ghp_", "github_pat_", "AIza", "hf_", "Bearer "):
        assert prefix not in text, f"Unexpected prefix {prefix!r} in .env.example"


def test_git_index_contains_no_forbidden_or_ignored_files() -> None:
    """git ls-files must not track credentials, runtime state, or .gitignore-matched files."""
    ls_proc = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        timeout=5.0,
        shell=False,
        check=True,
    )
    tracked = [
        line.strip().replace("\\", "/")
        for line in ls_proc.stdout.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    assert tracked
    bad = [p for p in tracked if _FORBIDDEN_TRACKED_RE.search(p)]
    assert bad == [], f"Forbidden files tracked in Git index: {bad}"

    ignored_tracked_proc = subprocess.run(
        ["git", "ls-files", "-c", "-i", "--exclude-standard"],
        cwd=REPO_ROOT,
        capture_output=True,
        timeout=5.0,
        shell=False,
        check=True,
    )
    ignored_tracked = [
        line.strip()
        for line in ignored_tracked_proc.stdout.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    assert ignored_tracked == [], f"Tracked files match .gitignore: {ignored_tracked}"
