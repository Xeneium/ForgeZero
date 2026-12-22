"""Unit tests for Phase 5 workspace-confined Git tools and snapshot export."""

from pathlib import Path

import pytest

from forgezero.tools import GitTools, WorkspaceTools


def test_git_lifecycle_commit_and_exact_snapshot_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitTools initializes, commits, diffs, logs, and exports exact commit snapshots."""
    monkeypatch.setenv("GROQ_API_KEY", "gsk_canary_should_not_leak_to_git")
    task_ws = tmp_path / "task_repo"
    task_ws.mkdir()
    snap_dir = tmp_path / "sentinel_snapshot"

    git = GitTools(task_ws, workspace_root=tmp_path)
    ws = WorkspaceTools(task_ws, workspace_root=tmp_path)

    assert git.init_repo()["ok"] is True
    assert git.git_diff()["ok"] is True  # unborn HEAD handled cleanly
    assert git.git_log()["commits"] == []

    ws.write_file("app.py", "VALUE = 1\n")
    st = git.git_status()
    assert st["ok"] is True and st["clean"] is False

    c1 = git.git_commit("Initial app")
    assert c1["ok"] is True
    sha = str(c1["commit_sha"])
    assert len(sha) == 40

    # Dirty uncommitted edit should not appear in exported snapshot
    ws.write_file("app.py", "VALUE = 999\n")
    assert "VALUE = 999" in str(git.git_diff()["diff"])
    assert len(git.git_log()["commits"]) == 1  # type: ignore[arg-type]
    assert sha in str(git.git_show_commit(sha)["output"])

    snap = git.export_commit_snapshot(sha, snap_dir)
    assert snap["ok"] is True
    assert snap["file_count"] == 1
    assert (snap_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_git_flag_injection_and_secret_commit_blocked(tmp_path: Path) -> None:
    """Flag-like refs and blocked secret files are rejected."""
    task_ws = tmp_path / "task_repo"
    task_ws.mkdir()
    git = GitTools(task_ws, workspace_root=tmp_path)
    git.init_repo()

    assert git.git_show_commit("--stat")["ok"] is False
    assert git.git_diff("-p")["ok"] is False
    assert git.export_commit_snapshot("--exec=evil", tmp_path / "snap")["ok"] is False

    (task_ws / ".env").write_text("GROQ_API_KEY=secret\n", encoding="utf-8")
    res = git.git_commit("Should block secret")
    assert res["ok"] is False
    assert "blocked" in str(res["error"]).lower()


def test_git_commit_ignores_caches_blocks_secret_json_and_scrubs_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git_commit(paths=None) skips cache dirs, refuses *.secret.json, and scrubs env."""
    from forgezero.tools.git_ops import _scrubbed_git_env

    monkeypatch.setenv("GROQ_API_KEY", "gsk_canary")
    monkeypatch.setenv("BAND_USER_API_KEY", "band_canary")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    scrubbed = _scrubbed_git_env()
    assert "GROQ_API_KEY" not in scrubbed
    assert "BAND_USER_API_KEY" not in scrubbed
    assert "CUDA_VISIBLE_DEVICES" not in scrubbed

    task_ws = tmp_path / "task_repo"
    task_ws.mkdir()
    git = GitTools(task_ws, workspace_root=tmp_path)
    ws = WorkspaceTools(task_ws, workspace_root=tmp_path)
    git.init_repo()

    (task_ws / "__pycache__").mkdir()
    (task_ws / "__pycache__" / "mod.cpython-313.pyc").write_bytes(b"pyc")
    (task_ws / ".pytest_cache").mkdir()
    (task_ws / ".pytest_cache" / "README.md").write_text("cache", encoding="utf-8")
    (task_ws / ".ruff_cache").mkdir()
    (task_ws / ".ruff_cache" / "CACHEDIR.TAG").write_text("tag", encoding="utf-8")
    (task_ws / ".venv").mkdir()
    (task_ws / ".venv" / "pyvenv.cfg").write_text("home=.", encoding="utf-8")
    ws.write_file("main.py", "x = 1\n")

    res = git.git_commit("Commit safe file ignoring caches")
    assert res["ok"] is True
    assert res["files"] == ["main.py"]

    (task_ws / "creds.secret.json").write_text('{"k":"v"}', encoding="utf-8")
    blocked = git.git_commit("Should block secret json")
    assert blocked["ok"] is False
    assert "blocked" in str(blocked["error"]).lower()


class _FakeStreamingProc:
    def __init__(
        self,
        stdout_bytes: bytes,
        *,
        stderr_bytes: bytes = b"",
        returncode: int = 0,
        block_wait: bool = False,
    ) -> None:
        import io

        self.stdout = io.BytesIO(stdout_bytes)
        self.stderr = io.BytesIO(stderr_bytes)
        self._returncode = returncode
        self._killed = False
        self._block_wait = block_wait

    def poll(self) -> int | None:
        return -9 if self._killed else self._returncode

    def kill(self) -> None:
        self._killed = True
        self._returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._block_wait and not self._killed:
            import subprocess

            raise subprocess.TimeoutExpired(["git", "archive"], timeout or 0.1)
        return self._returncode


def _make_tar_bytes(entries: list[tuple[str, bytes, bytes]]) -> bytes:
    """Build synthetic tar bytes; kind is b'file', b'dir', b'sym', b'lnk', or b'fifo'."""
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == b"dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            elif kind == b"sym":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tf.addfile(info)
            elif kind == b"lnk":
                info.type = tarfile.LNKTYPE
                info.linkname = "other.txt"
                tf.addfile(info)
            elif kind == b"fifo":
                info.type = tarfile.FIFOTYPE
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.mark.parametrize(
    ("member_name", "kind"),
    [
        ("../evil.txt", b"file"),
        ("sub/../../evil.txt", b"file"),
        ("sub\\..\\..\\evil.txt", b"file"),
        ("/etc/passwd", b"file"),
        ("C:/Windows/evil.txt", b"file"),
        ("link.txt", b"sym"),
        ("hard.txt", b"lnk"),
        ("pipe", b"fifo"),
    ],
)
def test_export_commit_snapshot_rejects_tar_slip(
    tmp_path: Path, member_name: str, kind: bytes
) -> None:
    """Traversal, absolute, backslash, symlink, hardlink, and FIFO members are rejected."""
    task_ws = tmp_path / "task_repo"
    task_ws.mkdir()
    raw_tar = _make_tar_bytes([(member_name, b"pwn", kind)])
    git = GitTools(
        task_ws,
        workspace_root=tmp_path,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(raw_tar),  # type: ignore[arg-type]
    )
    snap_out = tmp_path / "snap_out"
    res = git.export_commit_snapshot("1234567", snap_out)
    assert res["ok"] is False
    assert "unsafe tar member" in str(res["error"]).lower()
    assert not snap_out.exists()


def test_export_commit_snapshot_enforces_size_count_disk_and_cleanup(tmp_path: Path) -> None:
    """Streaming archive enforces archive, member, extracted, count, disk, and malformed limits."""
    task_ws = tmp_path / "task_repo"
    task_ws.mkdir()

    # Oversized archive byte stream
    big_tar = _make_tar_bytes([("ok.txt", b"a" * 2048, b"file")])
    git_arch = GitTools(
        task_ws,
        workspace_root=tmp_path,
        max_archive_bytes=512,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(big_tar),  # type: ignore[arg-type]
    )
    out_arch = tmp_path / "out_arch"
    r_arch = git_arch.export_commit_snapshot("1234567", out_arch)
    assert r_arch["ok"] is False
    assert "max_archive_bytes" in str(r_arch["error"])
    assert not out_arch.exists()

    # Oversized individual member
    member_tar = _make_tar_bytes([("big.bin", b"x" * 1024, b"file")])
    git_mem = GitTools(
        task_ws,
        workspace_root=tmp_path,
        max_member_bytes=256,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(member_tar),  # type: ignore[arg-type]
    )
    out_mem = tmp_path / "out_mem"
    r_mem = git_mem.export_commit_snapshot("1234567", out_mem)
    assert r_mem["ok"] is False
    assert "max_member_bytes" in str(r_mem["error"])
    assert not out_mem.exists()

    # Total extracted bytes cap with partial extraction cleanup
    multi_tar = _make_tar_bytes(
        [("first.txt", b"1" * 120, b"file"), ("second.txt", b"2" * 120, b"file")]
    )
    git_tot = GitTools(
        task_ws,
        workspace_root=tmp_path,
        max_extracted_bytes=200,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(multi_tar),  # type: ignore[arg-type]
    )
    out_tot = tmp_path / "out_tot"
    r_tot = git_tot.export_commit_snapshot("1234567", out_tot)
    assert r_tot["ok"] is False
    assert "max_extracted_bytes" in str(r_tot["error"])
    assert not out_tot.exists()
    assert not list(tmp_path.glob(".snapshot_stage_*"))

    # File count cap
    many_tar = _make_tar_bytes([(f"f{i}.txt", b"ok", b"file") for i in range(4)])
    git_cnt = GitTools(
        task_ws,
        workspace_root=tmp_path,
        max_archive_files=2,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(many_tar),  # type: ignore[arg-type]
    )
    out_cnt = tmp_path / "out_cnt"
    r_cnt = git_cnt.export_commit_snapshot("1234567", out_cnt)
    assert r_cnt["ok"] is False
    assert "max_archive_files" in str(r_cnt["error"])
    assert not out_cnt.exists()

    # Duplicate member shadowing rejected
    dup_tar = _make_tar_bytes([("a.txt", b"one", b"file"), ("a.txt", b"two", b"file")])
    git_dup = GitTools(
        task_ws,
        workspace_root=tmp_path,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(dup_tar),  # type: ignore[arg-type]
    )
    assert git_dup.export_commit_snapshot("1234567", tmp_path / "out_dup")["ok"] is False

    # Insufficient free disk space rejected
    git_disk = GitTools(
        task_ws,
        workspace_root=tmp_path,
        min_free_disk_bytes=10**18,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(b""),  # type: ignore[arg-type]
    )
    r_disk = git_disk.export_commit_snapshot("1234567", tmp_path / "out_disk")
    assert r_disk["ok"] is False
    assert "disk space" in str(r_disk["error"]).lower()

    # Malformed tar bytes rejected
    git_bad = GitTools(
        task_ws,
        workspace_root=tmp_path,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(b"not a tar stream" * 40),  # type: ignore[arg-type]
    )
    out_bad = tmp_path / "out_bad"
    assert git_bad.export_commit_snapshot("1234567", out_bad)["ok"] is False
    assert not out_bad.exists()
    assert not list(tmp_path.glob(".snapshot_stage_*"))

    # Timeout cleans up staging dir
    ok_tar = _make_tar_bytes([("a.txt", b"hi", b"file")])
    git_to = GitTools(
        task_ws,
        workspace_root=tmp_path,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(ok_tar, block_wait=True),  # type: ignore[arg-type]
    )
    out_to = tmp_path / "out_to"
    r_to = git_to.export_commit_snapshot("1234567", out_to)
    assert r_to["ok"] is False
    assert "timed out" in str(r_to["error"]).lower()
    assert not out_to.exists()
    assert not list(tmp_path.glob(".snapshot_stage_*"))


def test_git_env_and_config_hardening_and_snapshot_mode_normalization(tmp_path: Path) -> None:
    """Git commands disable hooks/fsmonitor/symlinks and archive normalizes non-shebang modes."""
    import os
    import stat

    from forgezero.tools.git_ops import _safe_git_config_args, _scrubbed_git_env

    env = _scrubbed_git_env()
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    cfg = _safe_git_config_args()
    assert f"core.hooksPath={os.devnull}" in cfg
    assert "core.fsmonitor=false" in cfg
    assert "protocol.file.allow=never" in cfg
    assert "core.symlinks=false" in cfg

    task_ws = tmp_path / "task_repo"
    task_ws.mkdir()
    raw_tar = _make_tar_bytes([("mod.py", b"x = 1\n", b"file")])
    git = GitTools(
        task_ws,
        workspace_root=tmp_path,
        popen_factory=lambda *a, **kw: _FakeStreamingProc(raw_tar),  # type: ignore[arg-type]
    )
    out_dir = tmp_path / "snap_mode"
    res = git.export_commit_snapshot("1234567", out_dir)
    assert res["ok"] is True
    extracted = out_dir / "mod.py"
    assert extracted.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(extracted.stat().st_mode) == 0o644
