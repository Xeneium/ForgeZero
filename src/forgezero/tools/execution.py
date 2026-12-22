"""Fail-closed sandbox execution tool wrappers for ForgeZero Phase 5."""

from pathlib import Path

from forgezero.inference.errors import sanitize_error_message
from forgezero.sandbox import (
    SandboxController,
    SandboxExecutionResult,
    SandboxPolicyViolationError,
    SandboxUnavailableError,
)
from forgezero.tools.repo_map import truncate_tool_output


class ExecutionTools:
    """Role-callable execution tools backed strictly by Phase 1's SandboxController."""

    def __init__(
        self,
        controller: SandboxController,
        task_workspace: str | Path,
        *,
        max_output_chars: int = 16_000,
    ) -> None:
        self.controller = controller
        self.task_workspace = Path(task_workspace)
        self.max_output_chars = max_output_chars

    def _run_op(
        self,
        operation: str,
        args: list[str] | None = None,
        *,
        max_output_chars: int | None = None,
        preserve_tail: bool = False,
    ) -> dict[str, object]:
        safe_args = list(args) if args is not None else []
        if len(safe_args) > 20:
            return {
                "ok": False,
                "status": "invalid_args",
                "operation": operation,
                "error": "Too many arguments (max 20).",
            }
        for a in safe_args:
            if not isinstance(a, str) or "\x00" in a or len(a) > 256:
                return {
                    "ok": False,
                    "status": "invalid_args",
                    "operation": operation,
                    "error": "Invalid argument in execution tool call.",
                }

        if not self.controller.policy.allow_execution:
            return {
                "ok": False,
                "status": "execution_blocked",
                "operation": operation,
                "error": (
                    "Sandbox execution is disabled (allow_execution=False). Verify Docker first."
                ),
            }

        try:
            res: SandboxExecutionResult = self.controller.run(
                self.task_workspace,
                operation,
                args=safe_args,
            )
        except SandboxUnavailableError as exc:
            return {
                "ok": False,
                "status": "execution_unavailable",
                "operation": operation,
                "error": sanitize_error_message(str(exc)),
            }
        except SandboxPolicyViolationError as exc:
            return {
                "ok": False,
                "status": "policy_violation",
                "operation": operation,
                "error": sanitize_error_message(str(exc)),
            }

        status = "timed_out" if res.timed_out else ("passed" if res.exit_code == 0 else "failed")
        cap = self.max_output_chars if max_output_chars is None else max_output_chars
        stdout_text, out_trunc = truncate_tool_output(res.stdout, cap, preserve_tail=preserve_tail)
        stderr_text, err_trunc = truncate_tool_output(res.stderr, cap, preserve_tail=preserve_tail)
        return {
            "ok": res.exit_code == 0 and not res.timed_out,
            "status": status,
            "operation": operation,
            "exit_code": res.exit_code,
            "timed_out": res.timed_out,
            "truncated": res.truncated or out_trunc or err_trunc,
            "cleanup_ok": res.cleanup_ok,
            "stdout": stdout_text,
            "stderr": stderr_text,
        }

    def run_python_version(self) -> dict[str, object]:
        """Run `python3 --version` inside the CPU-only sandbox."""
        return self._run_op("python_version")

    def run_pytest(
        self, args: list[str] | None = None, *, max_output_chars: int | None = None
    ) -> dict[str, object]:
        """Run `pytest` inside the CPU-only sandbox (tail-preserving when truncated)."""
        return self._run_op(
            "pytest",
            args if args is not None else ["-q"],
            max_output_chars=max_output_chars,
            preserve_tail=True,
        )

    def run_ruff(
        self, args: list[str] | None = None, *, max_output_chars: int | None = None
    ) -> dict[str, object]:
        """Run `ruff` inside the CPU-only sandbox."""
        return self._run_op(
            "ruff",
            args if args is not None else ["check", "."],
            max_output_chars=max_output_chars,
        )
