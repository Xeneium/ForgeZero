"""ForgeZero — Autonomous Self-Healing Software Factory."""

from forgezero.paths import WorkspaceBoundaryError, resolve_workspace_path, validate_task_workspace
from forgezero.sandbox import (
    SandboxController,
    SandboxError,
    SandboxExecutionResult,
    SandboxPolicyViolationError,
    SandboxUnavailableError,
)
from forgezero.sandbox_policy import MountSpec, SandboxConfigError, SandboxPolicy

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "MountSpec",
    "SandboxConfigError",
    "SandboxController",
    "SandboxError",
    "SandboxExecutionResult",
    "SandboxPolicy",
    "SandboxPolicyViolationError",
    "SandboxUnavailableError",
    "WorkspaceBoundaryError",
    "resolve_workspace_path",
    "validate_task_workspace",
]
