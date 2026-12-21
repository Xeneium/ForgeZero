"""Unit tests for sequential MultiStageRunner, snapshot export, and harness allowlisting."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from forgezero.stages.models import MultiStageConfig
from forgezero.stages.runner import (
    MultiStageRunner,
    discover_stage_specs,
    validate_harness_command,
)
from forgezero.tools.git_ops import GitTools
from forgezero.verification.models import GeneratedAcceptanceSuite


def test_discover_stage_specs_contiguous_and_rejects_gaps(tmp_path: Path) -> None:
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "stage-1.md").write_text("Build stage one.\n", encoding="utf-8")
    (specs_dir / "stage-2.md").write_text("Build stage two.\n", encoding="utf-8")
    specs = discover_stage_specs(specs_dir, tmp_path)
    assert [s.stage_name for s in specs] == ["stage-1", "stage-2"]

    (specs_dir / "stage-4.md").write_text("Gap stage.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="contiguous"):
        discover_stage_specs(specs_dir, tmp_path)


def test_validate_harness_command_allowlist(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="python -m harness"):
        validate_harness_command(["bash", "-c", "echo hi"], tmp_path)
    with pytest.raises(ValueError, match="harness/"):
        validate_harness_command(["python", "-m", "harness", "run"], tmp_path)

    (tmp_path / "harness").mkdir()
    ok = validate_harness_command(["python", "-m", "harness", "run", "--track", "demo"], tmp_path)
    assert ok == ["python", "-m", "harness", "run", "--track", "demo"]


@pytest.mark.anyio
async def test_multi_stage_runner_evolves_repo_and_stops_honestly_on_failure(
    tmp_path: Path,
) -> None:
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "stage-1.md").write_text("Stage 1 spec text.\n", encoding="utf-8")
    (specs_dir / "stage-2.md").write_text("Stage 2 spec text.\n", encoding="utf-8")
    (specs_dir / "stage-3.md").write_text("Stage 3 spec text.\n", encoding="utf-8")
    specs = discover_stage_specs(specs_dir, tmp_path)

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    git = GitTools(repo_dir, workspace_root=tmp_path)
    git.init_repo()
    out_root = tmp_path / "out"

    seen_regressions: dict[str, int] = {}

    async def executor(stage, base_sha, repo_path, regression_suites):
        seen_regressions[stage.stage_name] = len(regression_suites)
        if stage.stage_number == 2:
            return False, None, None, "simulated stage 2 failure"
        (repo_path / f"app_{stage.stage_number}.py").write_text(
            f"STAGE = {stage.stage_number}\n", encoding="utf-8"
        )
        res = git.git_commit(f"stage {stage.stage_number}")
        assert res["ok"] is True
        suite = GeneratedAcceptanceSuite(
            task_id=f"T-00{stage.stage_number}",
            test_filename=f"test_stage_{stage.stage_number}.py",
            test_code="def test_ok() -> None:\n    assert True\n",
            criteria_covered=["ok"],
            code_sha256="a" * 64,
        )
        return True, str(res["commit_sha"]), suite, None

    runner = MultiStageRunner(
        workspace_root=tmp_path,
        config=MultiStageConfig(run_id="ms-test-01", fresh_room_name="Fresh Official Test"),
        result_repo_dir=repo_dir,
        output_root=out_root,
        harness_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, b"", b""),
    )
    summary = await runner.execute(stages=specs, stage_executor=executor)
    assert summary.highest_verified_stage == 1
    assert summary.all_stages_verified is False
    assert seen_regressions == {"stage-1": 0, "stage-2": 1}
    assert (out_root / "stage-1" / "app_1.py").is_file()
    assert not (out_root / "stage-1" / ".git").exists()
    assert not (out_root / "stage-2").exists()
    assert (out_root / "stage_summary.json").is_file()
    assert (out_root / "interventions.json").is_file()


@pytest.mark.anyio
@pytest.mark.parametrize("harness_failure", [None, "exit", "timeout"])
async def test_harness_checks_committed_candidate_before_publication(
    tmp_path: Path, harness_failure: str | None
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (tmp_path / "harness").mkdir()
    for number in (1, 2, 3):
        (specs / f"stage-{number}.md").write_text(f"Build stage {number}.", encoding="utf-8")
    repo = tmp_path / "result"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    assert git.init_repo()["ok"]
    commits = []
    out = tmp_path / "out"

    async def executor(stage, base_sha, repo_path, _suites):
        assert repo_path == repo
        assert base_sha == (commits[-1] if commits else None)
        app = repo / "app.py"
        with app.open("a", encoding="utf-8") as handle:
            handle.write(f"STAGE_{stage.stage_number} = True\n")
        commit = git.git_commit(f"Build stage {stage.stage_number}")["commit_sha"]
        commits.append(commit)
        return True, commit, None, None

    def harness(argv, **kwargs):
        number = int(argv[-1])
        candidate = Path(argv[argv.index("--repo") + 1]) / f"stage-{number}"
        assert f"STAGE_{number}" in (candidate / "app.py").read_text()
        assert not (out / f"stage-{number}").exists()
        assert kwargs["shell"] is False
        if number == 2 and harness_failure == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(
            argv, int(number == 2 and harness_failure == "exit"), b"checked candidate", b""
        )

    runner = MultiStageRunner(
        workspace_root=tmp_path,
        result_repo_dir=repo,
        output_root=out,
        config=MultiStageConfig(
            run_id="ms-harness",
            fresh_room_name="Stage test",
            harness_cmd=["python", "-m", "harness", "run"],
        ),
        harness_runner=harness,
    )
    summary = await runner.execute(
        stages=discover_stage_specs(specs, tmp_path), stage_executor=executor
    )
    assert summary.result_repo_dir == "result"
    assert summary.stages[0].verified_commit_sha == commits[0]
    assert (out / "stage-1" / "app.py").read_text() == "STAGE_1 = True\n"
    if harness_failure:
        assert len(commits) == 2
        assert summary.stages[-1].status == "HARNESS_FAILED"
        assert not summary.all_stages_verified
        assert not (out / "stage-2").exists()
    else:
        assert summary.all_stages_verified
        assert "STAGE_1" in (out / "stage-2" / "app.py").read_text()


@pytest.mark.anyio
async def test_generic_harness_subprocess_receives_snapshot_and_bounds_output(
    tmp_path: Path,
) -> None:
    harness = tmp_path / "harness"
    harness.mkdir()
    (harness / "__main__.py").write_text(
        "from pathlib import Path\n"
        "from sys import argv\n"
        "repo = Path(argv[argv.index('--repo') + 1])\n"
        "stage = argv[argv.index('--stage') + 1]\n"
        "assert (repo / f'stage-{stage}' / 'app.txt').read_text() == 'committed'\n"
        "print('verified:' + 'x' * 100000)\n",
        encoding="utf-8",
    )
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "stage-1.md").write_text("Create a plain text artifact.", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    assert git.init_repo()["ok"]

    async def executor(_stage, _base, path, _suites):
        (path / "app.txt").write_text("committed", encoding="utf-8")
        return True, git.git_commit("Write artifact")["commit_sha"], None, None

    summary = await MultiStageRunner(
        workspace_root=tmp_path,
        result_repo_dir=repo,
        output_root=tmp_path / "out",
        config=MultiStageConfig(
            run_id="ms-subprocess",
            fresh_room_name="Generic harness test",
            harness_cmd=["python", "-m", "harness", "run"],
        ),
    ).execute(stages=discover_stage_specs(specs, tmp_path), stage_executor=executor)
    assert summary.all_stages_verified
    output = summary.stages[0].harness_output
    assert output is not None and output.startswith("verified:")
    assert len(output) <= 32768
