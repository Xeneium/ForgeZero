"""Explicitly invoked live diagnostic script for Phase 2 Groq validation.

This script is never imported by unit tests and must be invoked explicitly.
It loads only GROQ_* settings from the process environment (or --dotenv),
never prints credentials, and enforces a strict probe budget.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from pydantic import BaseModel

from forgezero.inference import (
    InferenceError,
    InferenceGateway,
    ToolRegistry,
    load_inference_config,
)
from forgezero.paths import resolve_workspace_path


class ProbeSchema(BaseModel):
    """Small validation schema for Probe 2 (structured output)."""

    status: str
    value: int


class ToolOutputSchema(BaseModel):
    """Combined validation schema for Probe 4 (tool calling + structured output)."""

    result: int
    used_tool: bool


async def _run_probes(
    dotenv_path: str | None,
    *,
    prefer_dotenv: bool,
    include_combined: bool,
    write_report: str | None,
) -> int:
    root = Path.cwd().resolve()
    config = load_inference_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=root,
        prefer_dotenv=prefer_dotenv,
    )
    gateway = InferenceGateway(config)
    report: dict[str, object] = {
        "phase": "PHASE_2",
        "provider": config.provider,
        "model": config.model,
        "probes": {},
        "status": "FAILED",
    }
    probes: dict[str, object] = {}

    try:
        print(f"Provider: {config.provider} | Model: {config.model}")
        print(
            f"Budget: max_requests={config.max_requests_per_run}, "
            f"max_tokens={config.max_tokens_per_run}, max_seconds={config.max_run_seconds}"
        )

        # Probe 1: Basic inference
        p1 = await gateway.run("Reply with exactly: FORGEZERO_PROBE_OK")
        probes["probe_1_basic"] = {
            "status": "LIVE_VERIFIED",
            "output": p1.output,
            "elapsed_seconds": round(p1.duration_seconds, 3),
            "input_tokens": p1.input_tokens,
            "output_tokens": p1.output_tokens,
            "total_tokens": p1.total_tokens,
        }
        print(
            f"[Probe 1 PASS] output={p1.output!r} elapsed={p1.duration_seconds:.3f}s "
            f"tokens=(in={p1.input_tokens}, out={p1.output_tokens}, total={p1.total_tokens})"
        )

        # Probe 2: Structured output
        p2 = await gateway.run(
            "Return a structured JSON object with status='ready' and value=7.",
            output_type=ProbeSchema,
        )
        if not isinstance(p2.output, ProbeSchema):
            raise TypeError(f"Expected ProbeSchema, got {type(p2.output).__name__}.")
        probes["probe_2_structured"] = {
            "status": "LIVE_VERIFIED",
            "output": p2.output.model_dump(),
            "elapsed_seconds": round(p2.duration_seconds, 3),
            "input_tokens": p2.input_tokens,
            "output_tokens": p2.output_tokens,
            "total_tokens": p2.total_tokens,
        }
        print(
            f"[Probe 2 PASS] status={p2.output.status!r} value={p2.output.value} "
            f"elapsed={p2.duration_seconds:.3f}s "
            f"tokens=(in={p2.input_tokens}, out={p2.output_tokens}, total={p2.total_tokens})"
        )

        # Probe 3: Controlled tool calling
        registry = ToolRegistry.with_demo_multiply(max_calls_per_run=2)
        p3 = await gateway.run(
            "You MUST call the `multiply` tool with a=6 and b=7, then state the result.",
            tools=registry,
        )
        if p3.tool_calls_made < 1 or not registry.call_log:
            probes["probe_3_tool_calling"] = {"status": "FAIL"}
            print("[Probe 3 FAIL] Model did not invoke the registered multiply tool.")
            return 1
        probes["probe_3_tool_calling"] = {
            "status": "LIVE_VERIFIED",
            "tool_calls": p3.tool_calls_made,
            "elapsed_seconds": round(p3.duration_seconds, 3),
            "input_tokens": p3.input_tokens,
            "output_tokens": p3.output_tokens,
            "total_tokens": p3.total_tokens,
        }
        print(
            f"[Probe 3 PASS] tool_calls={p3.tool_calls_made} call_log={registry.call_log} "
            f"output={p3.output!r} elapsed={p3.duration_seconds:.3f}s "
            f"tokens=(in={p3.input_tokens}, out={p3.output_tokens}, total={p3.total_tokens})"
        )

        # Probe 4 (optional): Combined tool calling + structured output
        if include_combined:
            comb_registry = ToolRegistry.with_demo_multiply(max_calls_per_run=2)
            p4 = await gateway.run(
                "You MUST call `multiply` with a=6 and b=7, then return JSON with "
                "result=42 and used_tool=true.",
                output_type=ToolOutputSchema,
                tools=comb_registry,
            )
            if not isinstance(p4.output, ToolOutputSchema):
                raise TypeError(f"Expected ToolOutputSchema, got {type(p4.output).__name__}.")
            if p4.tool_calls_made < 1 or p4.output.result != 42 or not p4.output.used_tool:
                probes["probe_4_combined"] = {"status": "FAIL"}
                print("[Probe 4 FAIL] Combined tool + structured output did not match.")
                return 1
            probes["probe_4_combined"] = {
                "status": "LIVE_VERIFIED",
                "tool_calls": p4.tool_calls_made,
                "output": p4.output.model_dump(),
                "elapsed_seconds": round(p4.duration_seconds, 3),
                "input_tokens": p4.input_tokens,
                "output_tokens": p4.output_tokens,
                "total_tokens": p4.total_tokens,
            }
            print(
                f"[Probe 4 PASS] tool_calls={p4.tool_calls_made} output={p4.output.model_dump()} "
                f"elapsed={p4.duration_seconds:.3f}s"
            )

        snap = gateway.budget.snapshot()
        report["probes"] = probes
        report["usage_summary"] = asdict(snap)
        report["status"] = "LIVE_VERIFIED"
        print(
            f"Summary: requests={snap.requests_attempted} (ok={snap.requests_succeeded}, "
            f"fail={snap.requests_failed}) total_tokens={snap.total_tokens} "
            f"elapsed={snap.elapsed_seconds:.3f}s est_cost={snap.estimated_cost_usd}"
        )
        return 0
    except InferenceError as exc:
        report["probes"] = probes
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["status"] = "BLOCKED"
        print(f"Live probe failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        if write_report:
            out_path = resolve_workspace_path(Path(write_report), root)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        await gateway.aclose()


def main() -> int:
    """CLI entry point for live Groq validation probes."""
    parser = argparse.ArgumentParser(description="Run Phase 2 live Groq validation probes.")
    parser.add_argument(
        "--dotenv",
        default=None,
        help="Optional workspace-local .env file path to read GROQ_* keys from.",
    )
    parser.add_argument(
        "--prefer-dotenv",
        action="store_true",
        help="Explicitly allow .env values to override process environment variables.",
    )
    parser.add_argument(
        "--include-combined-probe",
        action="store_true",
        help="Run Probe 4 (combined tool calling + structured output).",
    )
    parser.add_argument(
        "--write-report",
        default=None,
        help="Optional workspace-relative JSON report output path.",
    )
    args = parser.parse_args()
    return asyncio.run(
        _run_probes(
            args.dotenv,
            prefer_dotenv=args.prefer_dotenv,
            include_combined=args.include_combined_probe,
            write_report=args.write_report,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
