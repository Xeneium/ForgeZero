"""Clean-environment delivery and deterministic reproducible release CLI (Phase 10)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from forgezero.paths import resolve_workspace_path
from forgezero.release import ReleasePackager, verify_release_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description="Package a verified commit for clean delivery.")
    parser.add_argument("--source-repo", required=True, help="Workspace-relative Git repo path.")
    parser.add_argument("--commit-sha", required=True, help="Exact 7-40 hex commit SHA.")
    parser.add_argument("--run-id", required=True, help="Safe release slug.")
    parser.add_argument("--output-parent", default=".forgezero/releases")
    parser.add_argument("--docker-image", default="forgezero-sandbox:phase1")
    parser.add_argument("--confirm-clean-room-docker", action="store_true")
    parser.add_argument("--double-check-reproducible", action="store_true")
    parser.add_argument("--skip-ruff", action="store_true")
    parser.add_argument("--ignore-exe002", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    packager = ReleasePackager(
        workspace_root=root,
        output_parent=Path(args.output_parent),
    )
    release_dir, manifest = packager.package(
        source_repo=resolve_workspace_path(args.source_repo, root),
        commit_sha=args.commit_sha,
        run_id=args.run_id,
        confirm_clean_room_docker=args.confirm_clean_room_docker,
        double_check_reproducible=args.double_check_reproducible,
        run_ruff=not args.skip_ruff,
        ignore_exe002=args.ignore_exe002,
        docker_image=args.docker_image,
    )
    integrity_ok, mismatches = verify_release_bundle(release_dir)
    payload = {
        **manifest.model_dump(mode="json"),
        "release_dir": str(release_dir.relative_to(root)),
        "integrity_verified": integrity_ok,
        "integrity_mismatches": mismatches,
    }
    if args.write_report:
        out = resolve_workspace_path(Path(args.write_report), root)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(payload, indent=2))
    failed_clean_room = args.confirm_clean_room_docker and manifest.clean_room_status != "PASSED"
    return 0 if (integrity_ok and not failed_clean_room) else 1


if __name__ == "__main__":
    raise SystemExit(main())
