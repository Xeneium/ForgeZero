"""Unit tests for Phase 11 official challenge runner fail-closed gates."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from forgezero.inference.config import GroqInferenceConfig
from forgezero.rehearsal import RehearsalState
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools


def _load_script_module(script_relpath: str, name: str):
    path = Path(__file__).resolve().parents[1] / script_relpath
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_official_runner_dry_run_default_and_fail_closed_gates(tmp_path: Path) -> None:
    mod = _load_script_module(
        "scripts/submission/run_official_challenge.py", "run_official_challenge_test"
    )
    spec_dir = tmp_path / "specs"
    spec_dir.mkdir()
    (spec_dir / "stage-1.md").write_text("# Stage 1\nBuild something.\n", encoding="utf-8")

    # Missing --confirm-official-challenge
    errors = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=False,
        spec_dir=spec_dir,
        fresh_room_name="ForgeZero Official Run",
        result_repo_dir=tmp_path / "official_repo",
        allow_test_transport=False,
    )
    assert any("confirm-official-challenge" in e for e in errors)

    # Reused rehearsal room name rejected
    errors_room = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=True,
        spec_dir=spec_dir,
        fresh_room_name="ForgeZero Rehearsal 2",
        result_repo_dir=tmp_path / "official_repo",
        allow_test_transport=False,
    )
    assert any("fresh" in e.lower() or "reused" in e.lower() for e in errors_room)

    # Existing non-empty result repo rejected
    existing_repo = tmp_path / "existing_repo"
    existing_repo.mkdir()
    (existing_repo / "file.txt").write_text("stale\n", encoding="utf-8")
    errors_repo = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=True,
        spec_dir=spec_dir,
        fresh_room_name="ForgeZero Official 2026",
        result_repo_dir=existing_repo,
        allow_test_transport=False,
    )
    assert any("non-empty" in e.lower() or "already exists" in e.lower() for e in errors_repo)

    # Mock transport prohibited
    errors_mock = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=True,
        spec_dir=spec_dir,
        fresh_room_name="ForgeZero Official 2026",
        result_repo_dir=tmp_path / "official_repo",
        allow_test_transport=True,
    )
    assert any("test transport" in e.lower() or "band" in e.lower() for e in errors_mock)

    # Missing spec-dir rejected
    errors_specs = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=True,
        spec_dir=None,
        fresh_room_name="ForgeZero Official 2026",
        result_repo_dir=tmp_path / "official_repo",
        allow_test_transport=False,
    )
    assert any("spec" in e.lower() for e in errors_specs)

    # Valid gate passes
    ok_errors = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=True,
        spec_dir=spec_dir,
        fresh_room_name="ForgeZero Official 2026",
        result_repo_dir=tmp_path / "official_repo",
        allow_test_transport=False,
    )
    assert ok_errors == []


def test_official_runner_cli_dry_run_exits_zero() -> None:
    mod = _load_script_module(
        "scripts/submission/run_official_challenge.py", "run_official_challenge_cli"
    )
    assert mod.main(["--dry-run"]) == 0


def test_official_runner_requires_supported_harness_arguments(tmp_path: Path) -> None:
    mod = _load_script_module(
        "scripts/submission/run_official_challenge.py", "run_official_challenge_limitations"
    )
    specs = tmp_path / "specs"
    specs.mkdir()
    (tmp_path / "harness").mkdir()
    for stage in (1, 2):
        (specs / f"stage-{stage}.md").write_text("spec", encoding="utf-8")
    errors = mod.validate_official_challenge_gate(
        workspace_root=tmp_path,
        confirm_official_challenge=True,
        spec_dir=specs,
        fresh_room_name="Fresh room",
        result_repo_dir=tmp_path / "result",
        harness_cmd=["python", "-m", "harness"],
    )
    assert errors == ["Use --harness-cmd python -m harness run --track TRACK."]


@pytest.mark.parametrize(
    "failure", ["none", "exit", "timeout", "interrupted", "partial", "no-claim"]
)
def test_official_cli_runs_shared_stages_and_real_fixture_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    mod = _load_script_module("scripts/submission/run_official_challenge.py", "official_lifecycle")
    monkeypatch.chdir(tmp_path)
    specs = tmp_path / "specs"
    specs.mkdir()
    for number in (1, 2, 3):
        (specs / f"stage-{number}.md").write_text(f"Build generic stage {number}.")
    harness = tmp_path / "harness"
    harness.mkdir()
    (harness / "__main__.py").write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "def arg(name): return sys.argv[sys.argv.index(name) + 1]\n"
        "stage = int(arg('--stage'))\n"
        "assert arg('--mode') == 'isolated'\n"
        "repo = Path(arg('--repo'))\n"
        "rows = (repo / f'stage-{stage}' / 'app.txt').read_text().splitlines()\n"
        "assert rows == [str(i) for i in range(1, stage + 1)]\n"
        "for prior in range(1, stage):\n"
        "    rows = (repo / f'stage-{prior}' / 'app.txt').read_text().splitlines()\n"
        "    assert rows == [str(i) for i in range(1, prior + 1)]\n"
        "out = Path(arg('--out'))\n"
        "out.mkdir()\n"
        "print('fixture checked exact committed text')\n"
        f"failure = {failure!r}\n"
        "if stage == 2 and failure == 'exit': sys.exit(7)\n"
        "if stage == 2 and failure == 'timeout': time.sleep(20)\n"
        "claim = None if stage == 2 and failure == 'no-claim' else stage\n"
        "(out / 'report.json').write_text(json.dumps("
        "{'claimed_stage': claim, 'state': 'completed', 'mode': arg('--mode')}))\n",
        encoding="utf-8",
    )

    secret = SecretStr("synthetic-test-credential")

    async def room(*args, **kwargs):
        assert kwargs["require_fresh"]
        return "fixture-room"

    async def profile():
        return SimpleNamespace(data=SimpleNamespace(id="operator"))

    async def close(*_args):
        return None

    monkeypatch.setattr(mod, "_verify_current_sandbox", lambda *_: "fixture-image")
    monkeypatch.setattr(
        mod,
        "load_band_config",
        lambda *a, **k: SimpleNamespace(user_api_key=secret, rest_url="https://example.invalid"),
    )
    monkeypatch.setattr(
        mod, "load_inference_config", lambda *a, **k: GroqInferenceConfig(api_key=secret)
    )
    monkeypatch.setattr(
        mod, "CredentialStore", lambda *_: SimpleNamespace(load_agent_credential=lambda name: name)
    )
    monkeypatch.setattr(
        mod, "TeamProvisioner", lambda *_: SimpleNamespace(ensure_factory_room=room)
    )
    monkeypatch.setattr(mod, "BandAgentTransport", lambda *_: object())
    monkeypatch.setattr(
        mod,
        "AsyncRestClient",
        lambda **_: SimpleNamespace(human_api_profile=SimpleNamespace(get_my_profile=profile)),
    )
    monkeypatch.setattr(mod, "aclose_rest_client", close)

    repo = tmp_path / "requested-result"
    commits = []

    class FixtureRehearsal:
        def __init__(self, *, config, result_repo_dir, base_commit_sha, **_):
            assert result_repo_dir == repo
            assert base_commit_sha == (commits[-1] if commits else None)
            self.number = int(config.spec_text.strip()[-2])

        async def execute(self, **_):
            if self.number == 2 and failure == "interrupted":
                raise asyncio.CancelledError
            git = GitTools(repo, workspace_root=tmp_path)
            if self.number == 1:
                assert git.init_repo()["ok"]
            with (repo / "app.txt").open("a") as handle:
                handle.write(f"{self.number}\n")
            sha = git.git_commit(f"fixture stage {self.number}")["commit_sha"]
            commits.append(sha)
            return SimpleNamespace(
                report=SimpleNamespace(
                    final_state=RehearsalState.HANDOVER_READY,
                    final_commit_sha=sha,
                    post_run_audit=SimpleNamespace(verified_commit_sha=sha, passed=True),
                    autonomous_clean=True,
                    interventions=[],
                    deliverable_path=repo.name,
                ),
                transcript=SimpleNamespace(entries=[]),
                usage=SimpleNamespace(
                    total_requests=0,
                    total_tokens=None,
                    usage_complete=False,
                    total_elapsed_seconds=0,
                ),
            )

    monkeypatch.setattr(mod, "ProductionRehearsalRunner", FixtureRehearsal)
    if failure == "partial":
        original_export = GitTools.export_commit_snapshot

        def partial_export(git, sha, target):
            if len(commits) == 2:
                target.mkdir()
                (target / "partial.txt").write_text("incomplete")
                return {"ok": False, "error": "fixture write failure"}
            return original_export(git, sha, target)

        monkeypatch.setattr(GitTools, "export_commit_snapshot", partial_export)

    rc = mod.main(
        [
            "--confirm-official-challenge",
            "--confirm-band-key-replaced",
            "--run-id",
            "cli-fixture",
            "--spec-dir",
            str(specs),
            "--fresh-room-name",
            "Fresh fixture",
            "--result-repo-dir",
            str(repo),
            "--harness-timeout",
            "2",
            "--harness-cmd",
            "python",
            "-m",
            "harness",
            "run",
            "--track",
            "fixture",
        ]
    )
    out = tmp_path / ".forgezero" / "official_run" / "cli-fixture"
    manifest = json.loads((out / "run_manifest.json").read_text())
    assert manifest["overall_ok"] is (failure == "none")
    assert (out / "stages" / "stage-1" / "app.txt").read_text() == "1\n"
    if failure == "interrupted":
        assert rc == 130 and manifest["status"] == "INTERRUPTED"
        assert not (out / "stages" / "stage-2").exists()
        return
    assert rc == (0 if failure == "none" else 1)
    lifecycle = manifest["stage_lifecycle"]
    assert lifecycle["result_repo_dir"] == repo.name
    checked, stage2 = lifecycle["stages"][:2]
    assert checked["verified_commit_sha"] == stage2["base_commit_sha"] == commits[0]
    assert "fixture checked" in checked["harness_output"]
    assert (tmp_path / checked["harness_report"]).is_file()
    if failure == "none":
        assert (tmp_path / stage2["snapshot_dir"] / "app.txt").read_text() == "1\n2\n"
        assert stage2["verified_commit_sha"] == commits[1]
    else:
        assert len(commits) == 2
        assert not (out / "stages" / "stage-2").exists()
        assert stage2["status"] == ("FAILED" if failure == "partial" else "HARNESS_FAILED")


def test_sandbox_default_and_no_push_or_upload_code_in_submission_modules() -> None:
    assert SandboxPolicy().allow_execution is False

    repo_root = Path(__file__).resolve().parents[1]
    targets = list((repo_root / "scripts" / "submission").glob("*.py"))
    sub_pkg = repo_root / "src" / "forgezero" / "submission"
    if sub_pkg.exists():
        targets.extend(sub_pkg.glob("*.py"))

    forbidden_snippets = (
        "git push",
        "git remote add",
        "gh repo create",
        "gh release",
    )
    for file_path in targets:
        text = file_path.read_text(encoding="utf-8").lower()
        for snippet in forbidden_snippets:
            assert snippet not in text, f"Forbidden action {snippet!r} found in {file_path}"


def test_official_runner_reserves_recent_rooms_and_blocks_probe_legacy_ids(
    tmp_path: Path,
) -> None:
    mod = _load_script_module(
        "scripts/submission/run_official_challenge.py", "run_official_challenge_reserved"
    )
    spec_dir = tmp_path / "specs"
    spec_dir.mkdir()
    (spec_dir / "stage-1.md").write_text("# Stage 1\nBuild app.\n", encoding="utf-8")
    for bad_room in (
        "ForgeZero Diagnostic",
        "ForgeZero Factory",
        "ForgeZero Rehearsal",
        "ForgeZero readiness rehearsal 20261221",
        "ForgeZero Rehearsal Phase D",
        *(f"ForgeZero Rehearsal Live {n:02d}" for n in range(2, 21)),
    ):
        errs = mod.validate_official_challenge_gate(
            workspace_root=tmp_path,
            confirm_official_challenge=True,
            spec_dir=spec_dir,
            fresh_room_name=bad_room,
            result_repo_dir=tmp_path / "fresh_repo",
        )
        assert any("reused" in e.lower() for e in errs), f"Room not reserved: {bad_room}"
    assert len(mod.FORBIDDEN_AGENT_IDS) == 5
