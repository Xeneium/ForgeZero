"""Role-scoped ToolRegistry builder for ATLAS, FORGE, and SENTINEL."""

from pathlib import Path

from pydantic import BaseModel, Field

from forgezero.agents.roles import AgentRole
from forgezero.inference.tools import ToolRegistry
from forgezero.sandbox import SandboxController
from forgezero.tools.execution import ExecutionTools
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools


class _EmptyArgs(BaseModel):
    pass


class _ListFilesArgs(BaseModel):
    rel_path: str = "."
    max_entries: int = Field(default=200, ge=1, le=500)


class _ReadFileArgs(BaseModel):
    rel_path: str
    start_line: int = Field(default=1, ge=1)
    max_lines: int = Field(default=300, ge=1, le=1000)


class _WriteFileArgs(BaseModel):
    rel_path: str
    content: str


class _ReplaceInFileArgs(BaseModel):
    rel_path: str
    old_text: str
    new_text: str


class _GitDiffArgs(BaseModel):
    ref: str = "HEAD"


class _GitLogArgs(BaseModel):
    max_count: int = Field(default=10, ge=1, le=50)


class _GitShowCommitArgs(BaseModel):
    commit_sha: str


class _GitCommitArgs(BaseModel):
    message: str
    paths: list[str] | None = None


class _ExecArgs(BaseModel):
    args: list[str] | None = None


def build_role_tool_registry(
    role: AgentRole,
    *,
    task_workspace: str | Path,
    workspace_root: str | Path | None = None,
    git_repo_workspace: str | Path | None = None,
    controller: SandboxController | None = None,
    max_calls_per_run: int = 20,
    include_exec_tools: bool = True,
) -> ToolRegistry:
    """Construct a default-deny ToolRegistry scoped strictly to *role*."""
    ws = WorkspaceTools(task_workspace, workspace_root=workspace_root)
    registry = ToolRegistry(max_calls_per_run=max_calls_per_run)

    # Read-only workspace inspection (ATLAS, FORGE, SENTINEL)
    registry.register(
        name="list_files",
        description="List files and directories inside the task workspace.",
        arg_model=_ListFilesArgs,
        func=ws.list_files,
    )
    registry.register(
        name="read_file",
        description="Read UTF-8 text lines from a file inside the task workspace.",
        arg_model=_ReadFileArgs,
        func=ws.read_file,
    )

    # For SENTINEL inspecting a git-archive snapshot_dir (which omits .git/), only
    # register GitTools if git_repo_workspace is explicitly given or .git/ exists.
    git_target = git_repo_workspace if git_repo_workspace is not None else task_workspace
    include_git = (
        role != AgentRole.SENTINEL
        or git_repo_workspace is not None
        or (ws.task_workspace / ".git").exists()
    )
    if include_git:
        git = GitTools(git_target, workspace_root=workspace_root)
        registry.register(
            name="git_status",
            description="Show Git working tree status in the task workspace.",
            arg_model=_EmptyArgs,
            func=git.git_status,
        )
        registry.register(
            name="git_diff",
            description="Show bounded Git diff against HEAD or a commit SHA.",
            arg_model=_GitDiffArgs,
            func=git.git_diff,
        )
        registry.register(
            name="git_log",
            description="Show recent Git commits in the task workspace.",
            arg_model=_GitLogArgs,
            func=git.git_log,
        )
        if role in (AgentRole.ATLAS, AgentRole.SENTINEL):
            registry.register(
                name="git_show_commit",
                description="Show summary and patch for a specific commit SHA.",
                arg_model=_GitShowCommitArgs,
                func=git.git_show_commit,
            )
    else:
        git = None

    if role == AgentRole.FORGE and git is not None:
        registry.register(
            name="write_file",
            description="Create or overwrite a UTF-8 file inside the task workspace.",
            arg_model=_WriteFileArgs,
            func=ws.write_file,
        )
        registry.register(
            name="replace_in_file",
            description="Replace one unique occurrence of old_text with new_text in a file.",
            arg_model=_ReplaceInFileArgs,
            func=ws.replace_in_file,
        )
        registry.register(
            name="git_commit",
            description="Stage safe task files and commit changes with a message.",
            arg_model=_GitCommitArgs,
            func=git.git_commit,
        )

    if include_exec_tools and role in (AgentRole.FORGE, AgentRole.SENTINEL):
        ctrl = controller if controller is not None else SandboxController(ws.workspace_root)
        exe = ExecutionTools(ctrl, ws.task_workspace)
        registry.register(
            name="run_python_version",
            description="Run python3 --version inside the CPU-only sandbox.",
            arg_model=_EmptyArgs,
            func=exe.run_python_version,
        )
        registry.register(
            name="run_pytest",
            description="Run pytest inside the CPU-only sandbox.",
            arg_model=_ExecArgs,
            func=exe.run_pytest,
        )
        registry.register(
            name="run_ruff",
            description="Run ruff inside the CPU-only sandbox.",
            arg_model=_ExecArgs,
            func=exe.run_ruff,
        )

    return registry
