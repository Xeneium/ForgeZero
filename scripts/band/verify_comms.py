"""Live BAND WebSocket connectivity and Groq-backed reply verification CLI (Phase 3)."""

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import asdict
from pathlib import Path

from forgezero.band import (
    BandAgentTransport,
    BandError,
    CredentialStore,
    DiagnosticReplyOutcome,
    DiagnosticResponder,
    DiagnosticRoomManager,
    load_band_config,
    summarize_event_schema,
)
from forgezero.inference import (
    GroqInferenceConfig,
    InferenceGateway,
    load_inference_config,
)
from forgezero.paths import resolve_workspace_path


def _write_report(report_path: str | None, root: Path, payload: dict[str, object]) -> None:
    if not report_path:
        return
    resolved = resolve_workspace_path(Path(report_path), root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


async def _verify_connection(
    dotenv_path: str | None,
    *,
    prefer_dotenv: bool,
    sender_name: str | None,
    responder_name: str | None,
    write_report: str | None,
) -> int:
    root = Path.cwd().resolve()
    band_cfg = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    eff_sender = sender_name or band_cfg.sender_name
    eff_responder = responder_name or band_cfg.responder_name
    store = CredentialStore(root)
    sender_cred = store.load_agent_credential(eff_sender)
    responder_cred = store.load_agent_credential(eff_responder)
    if sender_cred is None or responder_cred is None:
        raise BandError("Missing local agent credentials; run bootstrap.py --register first.")

    room_mgr = DiagnosticRoomManager(band_cfg)
    room_id = await room_mgr.ensure_diagnostic_room(
        (sender_cred.agent_id, responder_cred.agent_id),
        allow_create=True,
    )

    sender_tx = BandAgentTransport(band_cfg, sender_cred)
    responder_tx = BandAgentTransport(band_cfg, responder_cred)
    try:
        s_id = await sender_tx.verify_identity()
        r_id = await responder_tx.verify_identity()
        await sender_tx.connect_and_join_room(room_id)
        await responder_tx.connect_and_join_room(room_id)
        payload: dict[str, object] = {
            "phase": "PHASE_3",
            "probe": "verify_connection",
            "room_id": room_id,
            "sender_id": s_id,
            "sender_state": sender_tx.state.value,
            "responder_id": r_id,
            "responder_state": responder_tx.state.value,
            "status": "CONNECTED",
        }
        _write_report(write_report, root, payload)
        print(json.dumps(payload, indent=2))
        return 0
    finally:
        await sender_tx.close()
        await responder_tx.close()


async def _verify_reply(
    dotenv_path: str | None,
    *,
    prefer_dotenv: bool,
    sender_name: str | None,
    responder_name: str | None,
    write_report: str | None,
) -> int:
    root = Path.cwd().resolve()
    band_cfg = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    eff_sender = sender_name or band_cfg.sender_name
    eff_responder = responder_name or band_cfg.responder_name
    base_groq = load_inference_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=root,
        prefer_dotenv=prefer_dotenv,
    )
    # Enforce conservative Phase 3 live probe limits
    groq_cfg = GroqInferenceConfig(
        api_key=base_groq.api_key,
        provider=base_groq.provider,
        model=base_groq.model,
        api_base_url=base_groq.api_base_url,
        request_timeout_seconds=base_groq.request_timeout_seconds,
        max_concurrency=1,
        max_retries=1,
        max_requests_per_run=min(base_groq.max_requests_per_run, 3),
        max_tokens_per_run=min(base_groq.max_tokens_per_run, 4000),
        max_output_tokens=min(base_groq.max_output_tokens, band_cfg.max_response_tokens),
        max_run_seconds=min(base_groq.max_run_seconds, 120.0),
    )

    store = CredentialStore(root)
    sender_cred = store.load_agent_credential(eff_sender)
    responder_cred = store.load_agent_credential(eff_responder)
    if sender_cred is None or responder_cred is None:
        raise BandError("Missing local agent credentials; run bootstrap.py --register first.")

    room_mgr = DiagnosticRoomManager(band_cfg)
    room_id = await room_mgr.ensure_diagnostic_room(
        (sender_cred.agent_id, responder_cred.agent_id),
        allow_create=True,
    )

    sender_tx = BandAgentTransport(band_cfg, sender_cred)
    responder_tx = BandAgentTransport(band_cfg, responder_cred)
    gateway = InferenceGateway(groq_cfg)
    dedup_path = root / ".forgezero" / "band" / "state" / "dedup.db"

    responder = DiagnosticResponder(
        transport=responder_tx,
        gateway=gateway,
        responder_id=responder_cred.agent_id,
        responder_name=eff_responder,
        allowed_room_id=room_id,
        allowed_sender_ids=frozenset({sender_cred.agent_id}),
        max_messages_per_run=1,
        max_replies_per_room=1,
        dedup_store_path=dedup_path,
    )

    challenge_token = f"FZ-PROBE-{uuid.uuid4().hex[:8].upper()}"
    reply_done = asyncio.Event()
    outcome_done = asyncio.Event()
    responder_outcome: list[DiagnosticReplyOutcome] = []
    sender_observed: list[str] = []
    observed_schemas: list[dict[str, str]] = []

    callback_errors: list[str] = []

    async def on_responder_msg(raw_event: object) -> None:
        try:
            observed_schemas.append(summarize_event_schema(raw_event))
            outcome = await responder.handle_raw_event(raw_event)
            if outcome.processed:
                responder_outcome.append(outcome)
                outcome_done.set()
            else:
                callback_errors.append(f"skipped:{outcome.reason}")
        except Exception as exc:  # noqa: BLE001
            callback_errors.append(f"{type(exc).__name__}:{exc}")

    async def on_sender_msg(raw_event: object) -> None:
        data = getattr(raw_event, "message", None) or getattr(raw_event, "data", None) or raw_event
        content = getattr(data, "content", None) or (
            data.get("content") if isinstance(data, dict) else None
        )
        sender = getattr(data, "sender_id", None) or (
            data.get("sender_id") if isinstance(data, dict) else None
        )
        if (
            isinstance(content, str)
            and challenge_token in content
            and sender == responder_cred.agent_id
        ):
            sender_observed.append(content)
            reply_done.set()

    try:
        await sender_tx.verify_identity()
        await responder_tx.verify_identity()
        await responder_tx.connect_and_join_room(room_id, on_message=on_responder_msg)
        await sender_tx.connect_and_join_room(room_id, on_message=on_sender_msg)

        challenge_text = f"@{eff_responder} Diagnostic challenge token: {challenge_token}"
        sent_id = await sender_tx.send_message(
            room_id,
            challenge_text,
            mention_ids=(responder_cred.agent_id,),
        )

        try:
            await asyncio.wait_for(
                asyncio.gather(reply_done.wait(), outcome_done.wait()),
                timeout=30.0,
            )
        except TimeoutError:
            raise BandError(
                f"Timed out waiting for reply. schemas={observed_schemas} "
                f"callback_errors={callback_errors} "
                f"responder_outcomes={len(responder_outcome)}"
            ) from None
        snap = gateway.budget.snapshot()
        payload: dict[str, object] = {
            "phase": "PHASE_3",
            "probe": "verify_reply",
            "room_id": room_id,
            "challenge_token": challenge_token,
            "challenge_message_id": sent_id,
            "challenge_matched": bool(sender_observed),
            "event_payload_schemas": observed_schemas,
            "responder_outcome": asdict(responder_outcome[0]) if responder_outcome else None,
            "sender_observed_reply": sender_observed[0] if sender_observed else None,
            "groq_usage": asdict(snap),
            "clean_shutdown": True,
            "status": "REPLY_VERIFIED" if sender_observed and responder_outcome else "FAILED",
        }
        _write_report(write_report, root, payload)
        print(json.dumps(payload, indent=2))
        return 0
    finally:
        await sender_tx.close()
        await responder_tx.close()
        await gateway.aclose()


def main() -> int:
    """CLI entry point for BAND live connectivity and reply verification."""
    parser = argparse.ArgumentParser(description="Verify BAND live connectivity and Groq reply.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--verify-connection", action="store_true")
    group.add_argument("--verify-reply", action="store_true")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument(
        "--prefer-dotenv",
        action="store_true",
        help="Explicitly allow .env values to override process environment variables.",
    )
    parser.add_argument("--sender-name", default=None)
    parser.add_argument("--responder-name", default=None)
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    try:
        if args.verify_connection:
            return asyncio.run(
                _verify_connection(
                    args.dotenv,
                    prefer_dotenv=args.prefer_dotenv,
                    sender_name=args.sender_name,
                    responder_name=args.responder_name,
                    write_report=args.write_report,
                )
            )
        return asyncio.run(
            _verify_reply(
                args.dotenv,
                prefer_dotenv=args.prefer_dotenv,
                sender_name=args.sender_name,
                responder_name=args.responder_name,
                write_report=args.write_report,
            )
        )
    except Exception as exc:  # noqa: BLE001
        err_payload = {
            "phase": "PHASE_3",
            "status": "BLOCKED",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
        _write_report(args.write_report, root, err_payload)
        print(json.dumps(err_payload), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
