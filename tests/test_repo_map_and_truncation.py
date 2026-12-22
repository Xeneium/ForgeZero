"""Unit tests for Phase 11 AST repo-map compaction and TPM-safe tool truncation."""

from __future__ import annotations

from pathlib import Path

from forgezero.sandbox import SandboxController, SandboxExecutionResult
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools import (
    ExecutionTools,
    GitTools,
    WorkspaceTools,
    build_repo_map,
    default_tpm_safe_tool_caps,
    truncate_tool_output,
)


def test_build_repo_map_deterministic_skips_secrets_and_handles_syntax_errors(
    tmp_path: Path,
) -> None:
    (tmp_path / "alpha.py").write_text(
        "class Ledger:\n"
        "    def add(self, amount: float, label: str = '') -> None:\n"
        "        pass\n\n"
        "def summarize(items: list[dict]) -> float:\n"
        "    return 0.0\n",
        encoding="utf-8",
    )
    (tmp_path / "broken.py").write_text("def oops(:\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=should_not_appear\n", encoding="utf-8")
    (tmp_path / "key.secret.json").write_text("{}", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "junk.py").write_text("x = 1\n", encoding="utf-8")

    map1 = build_repo_map(tmp_path, max_chars=4000, include_git_head=False)
    map2 = build_repo_map(tmp_path, max_chars=4000, include_git_head=False)
    assert map1 == map2
    assert "alpha.py" in map1
    assert "class Ledger" in map1
    assert "def add(self, amount, label)" in map1
    assert "def summarize(items)" in map1
    assert "broken.py" in map1 and "(syntax error)" in map1
    assert ".env" not in map1
    assert "key.secret.json" not in map1
    assert "__pycache__" not in map1

    capped = build_repo_map(tmp_path, max_chars=80, include_git_head=False)
    assert len(capped) <= 80
    assert "truncated" in capped


def test_build_repo_map_includes_git_head(tmp_path: Path) -> None:
    task_dir = tmp_path / "repo"
    task_dir.mkdir()
    git = GitTools(task_dir, workspace_root=tmp_path)
    assert git.init_repo()["ok"] is True
    (task_dir / "mod.py").write_text("def ping() -> str:\n    return 'ok'\n", encoding="utf-8")
    commit = git.git_commit("Add mod.py")
    assert commit["ok"] is True
    rmap = build_repo_map(task_dir, include_git_head=True)
    assert rmap.startswith("HEAD: ")


def test_per_tool_output_truncation_preserves_pytest_failure_tail(tmp_path: Path) -> None:
    caps = default_tpm_safe_tool_caps()
    assert caps["pytest"] == 4000
    assert caps["read_file"] == 6000

    body = "HEADER\n" + ("x" * 200) + "\nFAILED tests/test_x.py::test_boom"
    head_cut, h_trunc = truncate_tool_output(body, 60, preserve_tail=False)
    assert h_trunc is True and head_cut.startswith("HEADER") and "truncated" in head_cut

    tail_cut, t_trunc = truncate_tool_output(body, 80, preserve_tail=True)
    assert t_trunc is True and "FAILED tests/test_x.py::test_boom" in tail_cut

    # WorkspaceTools.read_file optional max_read_chars
    task_dir = tmp_path / "ws"
    task_dir.mkdir()
    (task_dir / "big.txt").write_text("A" * 500, encoding="utf-8")
    ws = WorkspaceTools(task_dir, workspace_root=tmp_path)
    res = ws.read_file("big.txt", max_read_chars=120)
    assert res["ok"] is True
    assert res["truncated"] is True
    assert len(str(res["content"])) <= 120

    # ExecutionTools.run_pytest preserves failure tail when truncated
    ctrl = SandboxController(task_dir, policy=SandboxPolicy(allow_execution=True))
    ctrl.run = lambda *a, **kw: SandboxExecutionResult(  # type: ignore[method-assign]
        exit_code=1,
        stdout="noise\n" * 50 + "SHORT SUMMARY: 1 failed in 0.2s",
        stderr="",
        truncated=False,
        timed_out=False,
        cleanup_ok=True,
        container_name="mock-pt",
        command=("docker", "run"),
    )
    exe = ExecutionTools(ctrl, tmp_path)
    pt = exe.run_pytest(["-q"], max_output_chars=100)
    assert pt["ok"] is False
    assert pt["truncated"] is True
    assert "SHORT SUMMARY: 1 failed in 0.2s" in str(pt["stdout"])
