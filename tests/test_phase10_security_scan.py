"""Phase 10 tests verifying zero-echo secret, credential-file, and PII scanning."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.security import scan_security as scanner


def test_scanner_detects_synthetic_secrets_without_echoing_raw_values(tmp_path: Path) -> None:
    canaries = {
        "groq": "gsk_" + "A" * 52,
        "sk": "sk-proj-" + "B" * 32,
        "aws": "AKIA" + "C" * 16,
        "gh": "ghp_" + "D" * 40,
        "bearer": "Z" * 24,
        "qtok": "Q" * 20,
    }
    sample = tmp_path / "docs" / "leak.md"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_text(
        f"GROQ={canaries['groq']}\n"
        f"OPENAI={canaries['sk']}\n"
        f"AWS={canaries['aws']}\n"
        f"GH={canaries['gh']}\n"
        f"Authorization: Bearer {canaries['bearer']}\n"
        f"-----BEGIN RSA PRIVATE KEY-----\n"
        f"https://example.invalid/x?token={canaries['qtok']}\n"
        f"path=C:\\Users\\example\\secret\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("DUMMY=1\n", encoding="utf-8")
    (tmp_path / "agent.secret.json").write_text("{}\n", encoding="utf-8")

    findings, _stats = scanner.scan_working_tree(tmp_path, target_rel=".")
    serialized = json.dumps(findings)
    rules = {f["rule_id"] for f in findings}
    assert "SEC_GROQ_KEY" in rules
    assert "SEC_PROVIDER_SK_KEY" in rules
    assert "SEC_AWS_ACCESS_KEY" in rules
    assert "SEC_GITHUB_TOKEN" in rules
    assert "SEC_BEARER_HEADER" in rules
    assert "SEC_PRIVATE_KEY_HEADER" in rules
    assert "SEC_QUERY_TOKEN" in rules
    assert "PATH_WIN_USERS_BS" in rules
    assert "CRED_FILE_PRESENT" in rules

    for raw_val in canaries.values():
        assert raw_val not in serialized


def test_env_example_placeholders_do_not_false_positive(tmp_path: Path) -> None:
    env_ex = tmp_path / ".env.example"
    env_ex.write_text(
        "GROQ_API_KEY=your_groq_api_key_here\nBAND_USER_API_KEY=your_band_user_api_key_here\n",
        encoding="utf-8",
    )
    findings, _stats = scanner.scan_working_tree(tmp_path, target_rel=".")
    assert findings == []
