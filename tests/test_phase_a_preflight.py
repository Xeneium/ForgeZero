"""Unit tests for Phase A read-only pre-flight and identity reconciliation gate."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from forgezero.rehearsal.artifacts import ArtifactSecurityError
from forgezero.sandbox_policy import SandboxPolicy
from scripts.ops.preflight_phase_a import (
    DIAGNOSTIC_ISOLATE_EXPECTED_IDS,
    PRODUCTION_KEEP_EXPECTED_IDS,
    audit_mention_routing,
    check_docker_baseline,
    check_env_hygiene,
    check_groq_tier,
    classify_band_agents,
    compute_gate_verdicts,
    evaluate_room_contamination,
    parse_groq_rate_limit_headers,
    run_preflight,
    write_redacted_report,
)


def _fake_groq_key(ch: str = "A") -> str:
    return "gsk" + "_" + (ch * 52)


def _fake_band_key(ch: str = "B") -> str:
    return "band" + "_" + (ch * 32)


def _completed(
    args: list[str],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(
        args=args,
        returncode=returncode,
        stdout=stdout.encode("utf-8"),
        stderr=stderr.encode("utf-8"),
    )


def _build_eight_remote_agents() -> list[dict[str, Any]]:
    return [
        {
            "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_atlas"],
            "name": "forgezero_atlas",
            "slug": "forgezero-atlas",
        },
        {
            "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_forge"],
            "name": "forgezero_forge",
            "slug": "forgezero-forge",
        },
        {
            "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_sentinel"],
            "name": "forgezero_sentinel",
            "slug": "forgezero-sentinel",
        },
        {
            "id": DIAGNOSTIC_ISOLATE_EXPECTED_IDS["forgezero_probe_sender"],
            "name": "forgezero_probe_sender",
            "slug": "forgezero-probe-sender",
        },
        {
            "id": DIAGNOSTIC_ISOLATE_EXPECTED_IDS["forgezero_probe_responder"],
            "name": "forgezero_probe_responder",
            "slug": "forgezero-probe-responde",
        },
        {"id": "11111111-1111-4111-8111-111111111111", "name": "ATLAS", "slug": "atlas"},
        {"id": "22222222-2222-4222-8222-222222222222", "name": "FORGE", "slug": "forge"},
        {"id": "33333333-3333-4333-8333-333333333333", "name": "SENTINEL", "slug": "sentinel"},
    ]


def test_classify_eight_remote_agents_and_anomalies() -> None:
    remote = _build_eight_remote_agents()
    local_registry = {
        name: {"agent_id": aid, "rest_url": "https://app.band.ai", "state": "CREDENTIALS_PERSISTED"}
        for name, aid in {**PRODUCTION_KEEP_EXPECTED_IDS, **DIAGNOSTIC_ISOLATE_EXPECTED_IDS}.items()
    }
    secret_presence = {name: True for name in local_registry}
    auth_results = {
        name: {"authenticated": True, "remote_id": aid, "error": None}
        for name, aid in PRODUCTION_KEEP_EXPECTED_IDS.items()
    }

    res = classify_band_agents(
        remote,
        local_registry,
        secret_presence,
        auth_results=auth_results,
        code_refs={"ATLAS": False, "FORGE": False, "SENTINEL": False},
    )
    assert res["status"] == "WARN"  # legacy duplicates still exist remotely
    by_class = res["counts_by_classification"]
    assert by_class["PRODUCTION_KEEP"] == 3
    assert by_class["DIAGNOSTIC_ISOLATE"] == 2
    assert by_class["LEGACY_DUPLICATE_RETIRE_CANDIDATE"] == 3
    assert by_class["UNKNOWN_REMOTE"] == 0
    assert res["flags"] == []

    legacy_rows = [
        a for a in res["agents"] if a["classification"] == "LEGACY_DUPLICATE_RETIRE_CANDIDATE"
    ]
    assert {r["display_name"] for r in legacy_rows} == {"ATLAS", "FORGE", "SENTINEL"}
    assert all(r["referenced_locally"] is False for r in legacy_rows)
    assert all(
        r["recommended_action"] == "MANUAL_ARCHIVE_OR_DELETE_IN_BAND_UI" for r in legacy_rows
    )

    # Anomaly: unknown agent + duplicate remote name + UUID mismatch + auth failure
    bad_remote = [
        *remote,
        {
            "id": "99999999-9999-4999-8999-999999999999",
            "name": "mystery_agent",
            "slug": "mystery-agent",
        },
        {
            "id": "88888888-8888-4888-8888-888888888888",
            "name": "forgezero_atlas",
            "slug": "forgezero-atlas-dup",
        },
    ]
    bad_remote[1] = {
        "id": "77777777-7777-4777-8777-777777777777",
        "name": "forgezero_forge",
        "slug": "forgezero-forge",
    }
    bad_res = classify_band_agents(
        bad_remote,
        local_registry,
        secret_presence,
        auth_results={
            "forgezero_atlas": {"authenticated": False, "remote_id": None, "error": "401"},
            "forgezero_forge": {
                "authenticated": True,
                "remote_id": "77777777-7777-4777-8777-777777777777",
                "error": None,
            },
            "forgezero_sentinel": {
                "authenticated": True,
                "remote_id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_sentinel"],
                "error": None,
            },
        },
    )
    assert bad_res["status"] == "FAIL"
    assert "DUPLICATE_REMOTE_NAME" in bad_res["flags"]
    assert "UUID_MISMATCH" in bad_res["flags"]
    assert "RECONCILIATION_REQUIRED" in bad_res["flags"]
    assert "AUTH_FAILED" in bad_res["flags"]
    assert bad_res["counts_by_classification"]["UNKNOWN_REMOTE"] == 1


def test_room_contamination_detects_probe_and_legacy_in_factory_and_rehearsal() -> None:
    remote = _build_eight_remote_agents()
    local_registry = {
        name: {"agent_id": aid, "rest_url": "https://app.band.ai", "state": "CREDENTIALS_PERSISTED"}
        for name, aid in {**PRODUCTION_KEEP_EXPECTED_IDS, **DIAGNOSTIC_ISOLATE_EXPECTED_IDS}.items()
    }
    classified = classify_band_agents(remote, local_registry, {k: True for k in local_registry})

    clean_rooms = [
        {
            "id": "9fc4990c-1d34-4847-ba8f-249d4e820af8",
            "title": "ForgeZero Factory",
            "participants": [
                {
                    "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_atlas"],
                    "name": "forgezero_atlas",
                    "type": "Agent",
                },
                {
                    "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_forge"],
                    "name": "forgezero_forge",
                    "type": "Agent",
                },
                {
                    "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_sentinel"],
                    "name": "forgezero_sentinel",
                    "type": "Agent",
                },
            ],
        },
        {
            "id": "9d77b57d-acb7-4787-8ab4-a65783388d21",
            "title": "ForgeZero Diagnostic",
            "participants": [
                {
                    "id": DIAGNOSTIC_ISOLATE_EXPECTED_IDS["forgezero_probe_sender"],
                    "name": "forgezero_probe_sender",
                    "type": "Agent",
                },
            ],
        },
    ]
    clean_res = evaluate_room_contamination(clean_rooms, classified["agents"])
    assert clean_res["status"] == "PASS"
    assert clean_res["contaminated_rooms"] == []

    contaminated_rooms = [
        {
            "id": "9fc4990c-1d34-4847-ba8f-249d4e820af8",
            "title": "ForgeZero Factory",
            "participants": [
                {
                    "id": PRODUCTION_KEEP_EXPECTED_IDS["forgezero_atlas"],
                    "name": "forgezero_atlas",
                    "type": "Agent",
                },
                {
                    "id": DIAGNOSTIC_ISOLATE_EXPECTED_IDS["forgezero_probe_sender"],
                    "name": "forgezero_probe_sender",
                    "type": "Agent",
                },
            ],
        },
        {
            "id": "d604b721-4065-437b-88bb-3945b10a9f16",
            "title": "ForgeZero Rehearsal",
            "participants": [
                {"id": "11111111-1111-4111-8111-111111111111", "name": "ATLAS", "type": "Agent"},
            ],
        },
    ]
    bad_res = evaluate_room_contamination(contaminated_rooms, classified["agents"])
    assert bad_res["status"] == "FAIL"
    assert len(bad_res["contaminated_rooms"]) == 2
    assert all(r["flag"] == "CONTAMINATED_ROOM" for r in bad_res["contaminated_rooms"])


def test_env_hygiene_detects_bom_conflicts_and_user_env_shadow_without_leak(tmp_path: Path) -> None:
    secret_dotenv = _fake_groq_key("X")
    secret_proc = _fake_groq_key("Y")
    secret_band = _fake_band_key("Z")
    (tmp_path / ".env").write_bytes(
        (
            f"\ufeffGROQ_API_KEY={secret_dotenv}\r\n"
            f"groq_api_key={secret_proc}\n"
            f"BAND_USER_API_KEY={secret_band}\n"
        ).encode()
    )
    (tmp_path / ".env.example").write_text(
        "GROQ_API_KEY=your_groq_api_key_here\nBAND_USER_API_KEY=your_band_user_api_key_here\n",
        encoding="utf-8",
    )

    res = check_env_hygiene(
        tmp_path,
        environ={"GROQ_API_KEY": secret_proc, "OTHER_VAR": "ignored"},
        user_env_keys_fn=lambda: ["GROQ_API_KEY", "BAND_USER_API_KEY"],
    )
    serialized = json.dumps(res)
    assert secret_dotenv not in serialized
    assert secret_proc not in serialized
    assert secret_band not in serialized
    assert res["utf8_bom"] is True
    assert "GROQ_API_KEY" in res["duplicate_normalized_keys"]
    assert "GROQ_API_KEY" in res["process_env_names"]
    assert "GROQ_API_KEY" in res["user_env_shadow_names"]
    assert "BAND_USER_API_KEY" in res["user_env_shadow_names"]
    assert res["env_example_placeholders_only"] is True
    assert res["status"] == "FAIL"  # conflicting duplicate normalized key


def test_audit_mention_routing_detects_bare_name_fallback(tmp_path: Path) -> None:
    (tmp_path / "src/forgezero/band").mkdir(parents=True)
    (tmp_path / "src/forgezero/agents").mkdir(parents=True)
    (tmp_path / "src/forgezero/rehearsal").mkdir(parents=True)

    (tmp_path / "src/forgezero/band/events.py").write_text(
        'is_mentioned = responder_id in msg.mentions or f"@{responder_name}" in msg.content\n',
        encoding="utf-8",
    )
    (tmp_path / "src/forgezero/band/transport.py").write_text(
        'ChatMessageRequestMentionsItem(id=mid, kind="mention")\n',
        encoding="utf-8",
    )
    (tmp_path / "src/forgezero/agents/handoffs.py").write_text(
        'mention_prefix = f"@{recipient_agent_name} " if recipient_agent_name else ""\n'
        "is_mentioned = (\n"
        '    self_agent_id in event.mentions or f"@[[{self_agent_id}]]" in event.content\n'
        ")\n",
        encoding="utf-8",
    )
    (tmp_path / "src/forgezero/agents/runtime.py").write_text(
        "rendered = render_band_message(outbound, recipient_agent_name=recipient_name)\n",
        encoding="utf-8",
    )
    (tmp_path / "src/forgezero/rehearsal/orchestrator.py").write_text(
        'if f"@[[{agent_id}]]" in event.content:\n    return True\n',
        encoding="utf-8",
    )

    res = audit_mention_routing(tmp_path)
    assert res["status"] == "WARN"
    assert res["outbound_structured_mentions_uuid"] is True
    assert res["outbound_content_uses_uuid_token"] is False
    assert any(f["kind"] == "outbound_bare_name" for f in res["findings"])
    assert any(f["kind"] == "inbound_name_fallback" for f in res["findings"])


def test_docker_baseline_missing_pipe_reports_blocked_honestly(tmp_path: Path) -> None:
    (tmp_path / "docker/sandbox").mkdir(parents=True)
    digest = "168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
    (tmp_path / "docker/sandbox/Dockerfile").write_text(
        f"ARG BASE_IMAGE=python:3.13-slim@sha256:{digest}\n"
        'RUN pip install "pytest==9.2.0" "ruff==0.17.7"\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "pytest"\nversion = "9.2.0"\n\n'
        '[[package]]\nname = "ruff"\nversion = "0.17.7"\n',
        encoding="utf-8",
    )

    def _pipe_missing_runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return _completed(
            args,
            returncode=1,
            stderr=(
                "error during connect: open //./pipe/docker_engine: "
                "The system cannot find the file specified."
            ),
        )

    res = check_docker_baseline(tmp_path, runner=_pipe_missing_runner)
    assert res["status"] == "BLOCKED"
    assert res["reason"] == "daemon_pipe_missing"
    assert res["image_present"] is False
    assert res["dockerfile_pins_match_lockfile"] is True

    verdicts = compute_gate_verdicts(
        {
            "local_environment": {"status": "PASS"},
            "env_hygiene": {"status": "PASS"},
            "mention_routing": {"status": "WARN"},
            "docker": res,
            "band": {"status": "PASS"},
            "groq": {"status": "PASS"},
        },
        live_flags={"docker": True, "band": True, "groq": True},
    )
    assert verdicts["phase_c_live_rehearsal_readiness"] == "NO_GO"


def test_groq_header_parsing_and_tier_probe_redacts_auth(tmp_path: Path) -> None:
    secret_key = _fake_groq_key("Q")
    captured_auth: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_auth.append(request.headers.get("authorization", ""))
        return httpx.Response(
            200,
            headers={
                "x-ratelimit-limit-requests": "30",
                "x-ratelimit-limit-tokens": "8000",
                "x-ratelimit-remaining-requests": "29",
                "x-ratelimit-remaining-tokens": "7960",
                "x-ratelimit-reset-requests": "2s",
                "x-ratelimit-reset-tokens": "300ms",
                "retry-after": "0",
                "x-organization-id": "org_should_be_ignored",
                "set-cookie": "session=secret_cookie",
            },
            json={
                "model": "openai/gpt-oss-20b",
                "usage": {"prompt_tokens": 18, "completion_tokens": 2, "total_tokens": 20},
                "choices": [{"message": {"role": "assistant", "content": "OK"}}],
            },
        )

    async def _run() -> dict[str, Any]:
        transport = httpx.MockTransport(_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await check_groq_tier(
                tmp_path,
                environ={"GROQ_API_KEY": secret_key},
                http_client=client,
            )

    res = asyncio.run(_run())

    assert len(captured_auth) == 1
    assert res["status"] == "PASS"
    assert res["tier_hint"] == "likely_free_tier_8k_tpm"
    assert res["usage"]["total_tokens"] == 20
    assert "x-ratelimit-limit-tokens" in res["rate_limit_headers"]
    assert "x-organization-id" not in res["rate_limit_headers"]
    assert "set-cookie" not in res["rate_limit_headers"]
    serialized = json.dumps(res)
    assert secret_key not in serialized
    assert "org_should_be_ignored" not in serialized
    assert "secret_cookie" not in serialized

    headers_paid, hint_paid = parse_groq_rate_limit_headers({"X-RateLimit-Limit-Tokens": "250000"})
    assert hint_paid == "likely_paid_or_higher_tier"
    assert headers_paid == {"x-ratelimit-limit-tokens": "250000"}

    _, hint_unknown = parse_groq_rate_limit_headers({})
    assert hint_unknown == "unknown_headers_absent"


def test_zero_echo_report_guard_blocks_raw_secrets(tmp_path: Path) -> None:
    canary_groq = _fake_groq_key("R")
    canary_bearer = "Bearer " + ("T" * 24)
    out_rel = ".forgezero/reports/test_phase_a.json"

    with pytest.raises(ArtifactSecurityError):
        write_redacted_report(
            {"error": f"boom {canary_groq}"},
            out_rel,
            tmp_path,
        )
    assert not (tmp_path / out_rel).exists()

    with pytest.raises(ArtifactSecurityError):
        write_redacted_report(
            {"error": f"header {canary_bearer}"},
            out_rel,
            tmp_path,
        )
    assert not (tmp_path / out_rel).exists()

    with pytest.raises(ArtifactSecurityError):
        write_redacted_report(
            {"error": "api_key=not_a_real_key_12345"},
            out_rel,
            tmp_path,
        )
    assert not (tmp_path / out_rel).exists()

    clean_path = write_redacted_report(
        {"status": "PASS", "note": "band_desktop_export=False", "user_key_present": True},
        out_rel,
        tmp_path,
    )
    assert clean_path.is_file()


def test_default_offline_preflight_makes_zero_live_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".gitignore").write_text(
        ".env\n.forgezero/\n.uv_cache/\n.pytest_tmp/\n*.secret.json\n*.db\n*.sqlite*\n",
        encoding="utf-8",
    )
    (tmp_path / "docker/sandbox").mkdir(parents=True)
    digest = "168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
    (tmp_path / "docker/sandbox/Dockerfile").write_text(
        f'FROM python:3.13-slim@sha256:{digest}\nRUN pip install "pytest==9.2.0" "ruff==0.17.7"\n',
        encoding="utf-8",
    )
    called_cmds: list[list[str]] = []

    def _fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        called_cmds.append(list(args))
        if args[0] == "docker":
            raise AssertionError("Docker must not be called in default offline mode.")
        if args[0] == "git" and args[1] == "ls-files":
            return _completed(args, stdout="README.md\n.env.example\n")
        if args[0] == "git" and args[1] == "check-ignore":
            return _completed(args, returncode=0, stdout=args[-1] + "\n")
        if args[0] == "git" and args[1] == "status":
            return _completed(args, stdout="")
        if args[0] == "git" and args[1] == "--version":
            return _completed(args, stdout="git version 2.47.0\n")
        if args[0] == "uv" and args[1] == "--version":
            return _completed(args, stdout="uv 0.13.5\n")
        if args[0] == "uv" and args[1] == "lock":
            return _completed(args, returncode=0)
        if args[0] == "wsl":
            return _completed(args, returncode=1, stderr="wsl unavailable")
        return _completed(args, returncode=0)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    report = run_preflight(
        workspace_root=tmp_path,
        check_docker=False,
        check_band=False,
        check_groq=False,
        environ={},
        user_env_keys_fn=list,
    )
    assert SandboxPolicy().allow_execution is False
    assert all(cmd[0] != "docker" for cmd in called_cmds)
    assert report["sections"]["docker"]["status"] == "SKIPPED"
    assert report["sections"]["band"]["status"] == "SKIPPED"
    assert report["sections"]["groq"]["status"] == "SKIPPED"
    assert report["verdicts"]["phase_c_live_rehearsal_readiness"] == "NO_GO"
