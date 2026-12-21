"""Structured, bounded, secret-redacted JSON-lines logger for ForgeZero."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from forgezero.band.errors import sanitize_band_error
from forgezero.inference.errors import sanitize_error_message
from forgezero.paths import resolve_workspace_path

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_QUERY_TOKEN_RE = re.compile(
    r"([?&](?:api[_-]?key|token|secret|key)=)([^&\s'\"]+)",
    re.IGNORECASE,
)

LogLevel = Literal["INFO", "WARNING", "ERROR"]
AgentRoleLabel = Literal["OPERATOR", "ATLAS", "FORGE", "SENTINEL", "SYSTEM"]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _redact_value(value: Any, extra_secrets: tuple[str, ...]) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    text = sanitize_error_message(text, secrets=extra_secrets)
    text = sanitize_band_error(text, secrets=extra_secrets)
    text = _QUERY_TOKEN_RE.sub(r"\1[REDACTED]", text)
    return text[:1000]


class StructuredEventLogger:
    """Writes bounded, redacted JSON-lines events strictly inside .forgezero/logs/."""

    def __init__(
        self,
        *,
        run_id: str,
        workspace_root: Path | None = None,
        log_dir: Path | None = None,
        max_bytes_per_file: int = 2_000_000,
        max_rotated_files: int = 3,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        cleaned = run_id.strip()
        if not RUN_ID_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid run_id {run_id!r}.")
        self.run_id = cleaned
        self.workspace_root = (
            Path(workspace_root).resolve() if workspace_root is not None else Path.cwd().resolve()
        )
        self.log_dir = (
            resolve_workspace_path(log_dir, self.workspace_root)
            if log_dir is not None
            else resolve_workspace_path(".forgezero/logs", self.workspace_root)
        )
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = resolve_workspace_path(f"{self.run_id}.jsonl", self.log_dir)
        self.max_bytes_per_file = max(1024, max_bytes_per_file)
        self.max_rotated_files = max(1, max_rotated_files)
        self._extra_secrets = tuple(s for s in extra_secrets if s and len(s) >= 6)
        self._closed = False

    def __enter__(self) -> StructuredEventLogger:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        """Mark this logger closed (all writes are flushed/fsynced eagerly)."""
        self._closed = True

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        if not self.log_path.is_file():
            return
        if self.log_path.stat().st_size + incoming_bytes <= self.max_bytes_per_file:
            return
        # Shift older rotations upward and drop anything past max_rotated_files.
        for idx in range(self.max_rotated_files, 0, -1):
            src = self.log_dir / (
                f"{self.run_id}.jsonl" if idx == 1 else f"{self.run_id}.{idx - 1}.jsonl"
            )
            dst = self.log_dir / f"{self.run_id}.{idx}.jsonl"
            if idx == self.max_rotated_files and dst.exists():
                dst.unlink(missing_ok=True)
            if src.is_file():
                os.replace(src, dst)

    def emit(
        self,
        *,
        component: str,
        event: str,
        level: LogLevel = "INFO",
        agent_role: AgentRoleLabel = "SYSTEM",
        correlation_id: str | None = None,
        task_id: str | None = None,
        commit_sha: str | None = None,
        hop_count: int | None = None,
        duration_ms: float | None = None,
        tokens_total: int | None = None,
        status: str | None = None,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Serialize, redact, rotate if needed, and append one JSONL event."""
        if self._closed:
            return {}
        record: dict[str, Any] = {
            "ts": _utc_now_iso(),
            "level": level,
            "run_id": self.run_id,
            "component": _redact_value(component, self._extra_secrets),
            "event": _redact_value(event, self._extra_secrets),
            "agent_role": agent_role,
            "correlation_id": (
                _redact_value(correlation_id, self._extra_secrets) if correlation_id else None
            ),
            "task_id": _redact_value(task_id, self._extra_secrets) if task_id else None,
            "commit_sha": _redact_value(commit_sha, self._extra_secrets) if commit_sha else None,
            "hop_count": hop_count,
            "duration_ms": round(duration_ms, 2) if duration_ms is not None else None,
            "tokens_total": tokens_total,
            "status": _redact_value(status, self._extra_secrets) if status else None,
            "detail": _redact_value(detail, self._extra_secrets) if detail else None,
        }
        line = json.dumps(record, ensure_ascii=True) + "\n"
        encoded = line.encode("utf-8", errors="replace")
        try:
            self._rotate_if_needed(len(encoded))
            with self.log_path.open("ab") as handle:
                handle.write(encoded)
                handle.flush()
        except OSError:
            pass
        return record


def summarize_log_file(path: Path) -> dict[str, Any]:
    """Read a JSONL event file and return bounded aggregate counts."""
    counts_by_level: Counter[str] = Counter()
    counts_by_role: Counter[str] = Counter()
    counts_by_event: Counter[str] = Counter()
    max_duration_ms = 0.0
    total_events = 0
    parse_errors = 0

    if not path.is_file():
        return {
            "exists": False,
            "total_events": 0,
            "error_count": 0,
            "parse_errors": 0,
            "max_duration_ms": 0.0,
            "counts_by_level": {},
            "counts_by_role": {},
            "counts_by_event": {},
        }

    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            parse_errors += 1
            continue
        if not isinstance(obj, dict):
            parse_errors += 1
            continue
        total_events += 1
        counts_by_level[str(obj.get("level", "UNKNOWN"))] += 1
        counts_by_role[str(obj.get("agent_role", "UNKNOWN"))] += 1
        counts_by_event[str(obj.get("event", "UNKNOWN"))] += 1
        dur = obj.get("duration_ms")
        if isinstance(dur, (int, float)) and dur > max_duration_ms:
            max_duration_ms = float(dur)

    return {
        "exists": True,
        "total_events": total_events,
        "error_count": counts_by_level.get("ERROR", 0),
        "parse_errors": parse_errors,
        "max_duration_ms": round(max_duration_ms, 2),
        "counts_by_level": dict(sorted(counts_by_level.items())),
        "counts_by_role": dict(sorted(counts_by_role.items())),
        "counts_by_event": dict(sorted(counts_by_event.items())),
    }
