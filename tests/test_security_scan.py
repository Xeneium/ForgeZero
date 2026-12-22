"""Unit tests for Phase B zero-echo scripts/security/scan_security.py."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from scripts.security.scan_security import run_ast_sast, run_security_scan


def test_scanner_detects_synthetic_secrets_and_never_echoes_values(tmp_path: Path) -> None:
    groq_tok = "gsk" + "_" + ("A" * 32)
    sk_tok = "sk" + "-proj-" + ("B" * 28)
    aws_tok = "AKIA" + ("1234567890ABCDEF")
    gh_tok = "ghp" + "_" + ("C" * 38)
    bearer_tok = "Bearer " + ("D" * 24)
    pem_hdr = "-----BEGIN " + "PRIVATE KEY-----"
    query_tok = "https://example.invalid/cb?api_key=" + ("E" * 20)

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "bad.py").write_text(
        "\n".join(
            [
                f'X1 = "{groq_tok}"',
                f'X2 = "{sk_tok}"',
                f'X3 = "{aws_tok}"',
                f'X4 = "{gh_tok}"',
                f"# Authorization: {bearer_tok}",
                f"# {pem_hdr}",
                f'URL = "{query_tok}"',
                r'HOME_WIN = "C:\Users\alice\secret"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (src_dir / "creds.secret.json").write_text('{"k": "v"}', encoding="utf-8")
    (tmp_path / ".env.example").write_text(
        "GROQ_API_KEY=your_groq_api_key_here\nBAND_USER_API_KEY=your_band_user_api_key_here\n",
        encoding="utf-8",
    )

    report = run_security_scan(workspace_root=tmp_path, mode="working-tree", fail_on="high")
    serialized = json.dumps(report)

    assert report["status"] == "FINDINGS_BLOCKED"
    assert report["zero_echo"] is True
    # Zero raw secret leakage in serialized report
    for leak in (groq_tok, sk_tok, aws_tok, gh_tok, "D" * 24, "E" * 20, r"C:\Users\alice"):
        assert leak not in serialized

    rule_ids = {f["rule_id"] for f in report["findings"]}
    assert "SEC_GROQ_KEY" in rule_ids
    assert "SEC_PROVIDER_SK_KEY" in rule_ids
    assert "SEC_AWS_ACCESS_KEY" in rule_ids
    assert "SEC_GITHUB_TOKEN" in rule_ids
    assert "SEC_BEARER_HEADER" in rule_ids
    assert "SEC_PRIVATE_KEY_HEADER" in rule_ids
    assert "SEC_QUERY_TOKEN" in rule_ids
    assert "PATH_WIN_USERS_BS" in rule_ids
    assert "CRED_FILE_PRESENT" in rule_ids
    # .env.example placeholders must not false-positive
    assert all(f["file_path"] != ".env.example" for f in report["findings"])


def test_scanner_detects_git_history_secret_without_echo(tmp_path: Path) -> None:
    secret_val = "gsk" + "_" + ("Z" * 30)
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@local"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    leak_file = tmp_path / "notes.txt"
    leak_file.write_text(f"token={secret_val}\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "add note"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    leak_file.unlink()
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "remove note"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    report = run_security_scan(workspace_root=tmp_path, mode="git-history", fail_on="high")
    serialized = json.dumps(report)
    assert report["status"] == "FINDINGS_BLOCKED"
    assert secret_val not in serialized
    assert any(
        f["rule_id"] == "SEC_GROQ_KEY" and f["commit_sha"] is not None for f in report["findings"]
    )


def test_ast_sast_detects_dangerous_calls(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "unsafe.py").write_text(
        "import subprocess, sqlite3, pickle\n"
        "eval('1+1')\n"
        "subprocess.run('echo hi', shell=True)\n"
        "conn = sqlite3.connect(':memory:')\n"
        "conn.execute(f'SELECT * FROM t WHERE id={1}')\n"
        "pickle.loads(b'')\n",
        encoding="utf-8",
    )
    findings = run_ast_sast(tmp_path)
    rules = {f["rule_id"] for f in findings}
    assert "AST_EVAL" in rules
    assert "AST_SUBPROCESS_SHELL_TRUE" in rules
    assert "AST_SQL_FORMATTED" in rules
    assert "AST_UNSAFE_DESERIALIZE" in rules


def test_scanner_entropy_reviewed_hash_handle_allowlist_and_extra_ast(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    high_ent = "aB3xK9mQ2pR7vL4wN8zT1cF6hJ5dG0yS"
    sha_hex = "0123456789abcdef" * 4
    jwt_tok = "eyJ" + "abcDEF123" + ".eyJ" + "xyzUVW456" + "." + "sig_789012"
    handle = "@" + "sa" + "kthixenium"
    (docs_dir / "note.md").write_text(
        "\n".join(
            [
                f'custom_token = "{high_ent}"',
                f'manifest_sha256_key = "{sha_hex}"',
                f"JWT={jwt_tok}",
                f"Author: {handle}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / ".netrc").write_text("machine example\n", encoding="utf-8")
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "ops.py").write_text(
        "import os, random, subprocess, tarfile\n"
        "print(os.environ)\n"
        "x = random.uniform(0.0, 1.0)\n"
        "subprocess.run(['echo', 'ok'])\n"
        "tarfile.open('x').extractall('.')\n",
        encoding="utf-8",
    )

    rep_strict = run_security_scan(
        workspace_root=tmp_path,
        mode="working-tree",
        fail_on="high",
    )
    assert any(f["rule_id"] == "PATH_LOCAL_USERNAME" for f in rep_strict["findings"])

    rep_allow = run_security_scan(
        workspace_root=tmp_path,
        mode="working-tree",
        fail_on="high",
        allowed_public_handles=(handle,),
    )
    serialized = json.dumps(rep_allow)
    assert high_ent not in serialized
    assert jwt_tok not in serialized
    rules = {f["rule_id"] for f in rep_allow["findings"]}
    assert "SEC_HIGH_ENTROPY_TOKEN" in rules
    assert "SEC_REVIEWED_SHA256_HEX" in rules
    assert "SEC_JWT_TOKEN" in rules
    assert "CRED_FILE_PRESENT" in rules
    assert "AST_ENV_DUMP" in rules
    assert "AST_INSECURE_RANDOM" in rules
    assert "AST_SUBPROCESS_NO_TIMEOUT" in rules
    assert "AST_ARCHIVE_EXTRACT" in rules
    assert "PATH_LOCAL_USERNAME" not in rules
    assert rep_allow["rotation_banner"] == "CRITICAL — ROTATION REQUIRED (USER ACTION)"


def test_cross_layer_redaction_credentials_packager_and_harness_env(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Verify SEC-03/09/10/11/13/16 surgical fixes across error redaction, env scrub, and store."""
    import asyncio

    import pytest

    from forgezero.band.credentials import CredentialStore
    from forgezero.band.errors import BandRegistrationError, sanitize_band_error
    from forgezero.inference.errors import sanitize_error_message
    from forgezero.release.packager import _is_forbidden_rel
    from forgezero.stages.models import MultiStageConfig
    from forgezero.stages.runner import MultiStageRunner

    aiza = "AIza" + "A" * 35
    hf = "hf" + "_" + "B" * 30
    qtok = "Q" * 20
    msg = f"k1={aiza} k2={hf} access_token={qtok} https://x.invalid/cb?access_token={qtok}"
    cleaned = sanitize_error_message(msg)
    for raw in (aiza, hf, qtok):
        assert raw not in cleaned
    assert qtok not in sanitize_band_error(f"https://x.invalid/?access_token={qtok}")

    store = CredentialStore(tmp_path)
    with pytest.raises(BandRegistrationError):
        store._validate_agent_name("forgezero_atlas.")  # noqa: SLF001

    assert _is_forbidden_rel("app.secrets.json") is True
    assert _is_forbidden_rel(".netrc") is True
    assert _is_forbidden_rel(".env.") is True
    assert _is_forbidden_rel("id_ed25519") is True

    captured_env: list[dict[str, str]] = []

    def fake_runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        captured_env.append(dict(kwargs.get("env") or {}))  # type: ignore[arg-type]
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")

    assert hasattr(monkeypatch, "setenv")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "S" * 32)  # type: ignore[attr-defined]
    repo = tmp_path / "repo"
    out = tmp_path / "out"
    repo.mkdir()
    out.mkdir()
    runner = MultiStageRunner(
        workspace_root=tmp_path,
        config=MultiStageConfig(run_id="sec-env-01", fresh_room_name="ForgeZero Sec Env Test"),
        result_repo_dir=repo,
        output_root=out,
        harness_runner=fake_runner,
    )
    rc, _out = asyncio.run(runner._check_harness(["python", "-m", "harness", "check"]))  # noqa: SLF001
    assert rc == 0
    assert captured_env and "GROQ_API_KEY" not in captured_env[0]

    # Verify categorized counters & skipped binary list metadata
    bin_file = tmp_path / "src" / "sample.bin"
    bin_file.parent.mkdir(parents=True, exist_ok=True)
    bin_file.write_bytes(b"\x00\x01\x02binary")
    rep = run_security_scan(workspace_root=tmp_path, mode="working-tree", fail_on="high")
    assert "real_secret_findings" in rep
    assert "synthetic_test_fixtures" in rep
    assert "skipped_binaries_list" in rep["working_tree_stats"]
    assert any(
        entry["file_path"] == "src/sample.bin"
        for entry in rep["working_tree_stats"]["skipped_binaries_list"]
    )
