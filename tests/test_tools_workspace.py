"""Unit tests for Phase 5 workspace file tools."""

import subprocess
from pathlib import Path

import pytest

from forgezero.tools import WorkspaceTools


def test_list_read_write_and_replace_in_file(tmp_path: Path) -> None:
    """WorkspaceTools lists, reads, writes, and uniquely replaces inside task_workspace."""
    task_ws = tmp_path / "task_1"
    task_ws.mkdir()
    (task_ws / ".git").mkdir()
    (task_ws / ".git" / "config").write_text("ignored", encoding="utf-8")
    (task_ws / ".env").write_text("SECRET=should_hide", encoding="utf-8")

    ws = WorkspaceTools(task_ws, workspace_root=tmp_path, max_file_bytes=500, max_list_entries=2)
    w_res = ws.write_file("pkg/calc.py", "def add(a, b):\n    return a - b\n")
    assert w_res["ok"] is True

    # Blocked paths rejected
    assert ws.write_file(".env", "BAD=1")["ok"] is False
    assert ws.write_file("creds.secret.json", "{}")["ok"] is False
    assert ws.write_file("../escape.py", "x")["ok"] is False
    assert ws.read_file(".env")["ok"] is False

    # Oversized write rejected
    assert ws.write_file("big.txt", "A" * 600)["ok"] is False

    # list_files skips .git and .env and respects max_entries
    ws.write_file("pkg/other.py", "x = 1\n")
    ws.write_file("pkg/third.py", "y = 2\n")
    listed = ws.list_files()
    assert listed["ok"] is True
    assert listed["truncated"] is True
    assert len(listed["entries"]) == 2  # type: ignore[arg-type]
    assert not any(".env" in e or ".git" in e for e in listed["entries"])  # type: ignore[attr-defined]

    # read_file slicing and binary rejection
    rd = ws.read_file("pkg/calc.py", start_line=2, max_lines=1)
    assert rd["ok"] is True and rd["content"] == "    return a - b"
    (task_ws / "bin.dat").write_bytes(b"\xff\xfe\x00\x01")
    assert ws.read_file("bin.dat")["ok"] is False

    # replace_in_file: 0 matches, >1 matches, and unique match
    assert ws.replace_in_file("pkg/calc.py", "not_found", "x")["ok"] is False
    assert ws.replace_in_file("pkg/calc.py", " ", "_")["ok"] is False
    rep = ws.replace_in_file("pkg/calc.py", "return a - b", "return a + b")
    assert rep["ok"] is True
    assert "return a + b" in str(ws.read_file("pkg/calc.py")["content"])


@pytest.mark.skipif(
    __import__("sys").platform != "win32",
    reason="Windows NTFS junction test applies only on Windows.",
)
def test_workspace_tools_blocks_windows_junction_escape(tmp_path: Path) -> None:
    """Windows NTFS junctions escaping task_workspace are blocked."""
    task_ws = tmp_path / "task_1"
    forbidden = tmp_path / "forbidden"
    task_ws.mkdir()
    forbidden.mkdir()
    (forbidden / "secret.txt").write_text("secret", encoding="utf-8")
    junction = task_ws / "escape_j"

    try:
        import _winapi

        _winapi.CreateJunction(str(forbidden), str(junction))
    except Exception:
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(forbidden)],
            capture_output=True,
            text=True,
            shell=False,
        )
        if proc.returncode != 0:
            pytest.skip(f"Unable to create NTFS junction: {proc.stderr.strip()}")

    try:
        ws = WorkspaceTools(task_ws, workspace_root=tmp_path)
        assert ws.read_file("escape_j/secret.txt")["ok"] is False
    finally:
        if junction.exists():
            subprocess.run(["cmd", "/c", "rmdir", str(junction)], capture_output=True, shell=False)


@pytest.mark.parametrize(
    "bad_rel",
    [
        ".ENV",
        ".Env.Local",
        ".GIT/config",
        "key.SECRET.JSON",
        ".env.",
        ".env ",
        "CON",
        "con.txt",
        "NUL",
        "COM1.log",
        "file.txt::$DATA",
        r"\\server\share\secret.txt",
        "//server/share/secret.txt",
        "ok.py\r\n.env",
        "app.secrets.json",
        "cert.p12",
        "bundle.pfx",
        "store.jks",
        "vault.kdbx",
        "blob.dpapi",
        "vpn.ovpn",
        "credentials.json",
        ".netrc",
        ".pypirc",
        ".npmrc",
        "id_rsa",
        "id_ed25519_prod",
        "serviceAccountKey.json",
        "service-account-prod.json",
    ],
)
def test_windows_traps_and_case_variants_blocked(bad_rel: str) -> None:
    """Case-insensitive secrets, trailing dot/space, device names, ADS, and UNC paths block."""
    from forgezero.tools.workspace import is_blocked_relative_path

    assert is_blocked_relative_path(bad_rel) is True
