"""Optional BAND handoffs around the existing plan, implementation and audit flow."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from forgezero.agents.release_roles import MANDATES, ReleaseRole, ReleaseVerdict, Requirements
from forgezero.agents.roles import AgentRole
from forgezero.band.credentials import AgentCredentialRecord
from forgezero.band.errors import BandMessageError
from forgezero.band.events import InboundBandMessage, parse_and_validate_event
from forgezero.band.transport import BandAgentTransport
from forgezero.inference.budget import RunBudgetTracker
from forgezero.inference.history import ConversationSession
from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import has_private_key_material, sanitize_text
from forgezero.rehearsal.models import PostRunAuditResult
from forgezero.tools.git_ops import GitTools

if TYPE_CHECKING:
    from forgezero.rehearsal.orchestrator import ProductionRehearsalRunner

PREFIX = "forgezero-phase2:"

DependencyReviewStatus = Literal["VERIFIED", "FAILED", "UNKNOWN"]

SUPPORTED_ECOSYSTEM_MANIFESTS: dict[str, frozenset[str]] = {
    "python": frozenset(
        {
            "pyproject.toml",
            "setup.py",
            "setup.cfg",
            "pipfile",
            "pipfile.lock",
            "uv.lock",
            "poetry.lock",
            "pdm.lock",
            "conda.yml",
            "conda-lock.yml",
            "environment.yml",
            "environment.yaml",
            "tox.ini",
            "noxfile.py",
        }
    ),
    "javascript": frozenset(
        {
            "package.json",
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "bun.lock",
            "bun.lockb",
            "npm-shrinkwrap.json",
            ".npmrc",
        }
    ),
    "go": frozenset({"go.mod", "go.sum", "go.work", "go.work.sum"}),
    "rust": frozenset({"cargo.toml", "cargo.lock"}),
    "jvm": frozenset(
        {
            "pom.xml",
            "build.gradle",
            "build.gradle.kts",
            "settings.gradle",
            "settings.gradle.kts",
            "gradle.lockfile",
            "libs.versions.toml",
            "build.sbt",
            "ivy.xml",
        }
    ),
    "ruby": frozenset({"gemfile", "gemfile.lock"}),
    "dotnet": frozenset({"packages.config", "packages.lock.json", "directory.packages.props"}),
    "php": frozenset({"composer.json", "composer.lock"}),
    "cpp": frozenset({"conanfile.txt", "conanfile.py", "vcpkg.json", "cmakelists.txt"}),
    "dart": frozenset({"pubspec.yaml", "pubspec.lock"}),
    "elixir": frozenset({"mix.exs", "mix.lock", "rebar.config"}),
    "swift": frozenset({"package.swift", "package.resolved", "podfile", "podfile.lock"}),
    "containers": frozenset(
        {
            "dockerfile",
            "containerfile",
            "docker-compose.yml",
            "docker-compose.yaml",
            "compose.yml",
            "compose.yaml",
        }
    ),
    "nix": frozenset({"flake.nix", "flake.lock", "default.nix", "shell.nix"}),
    "terraform": frozenset({".terraform.lock.hcl"}),
}

_SUPPORTED_SUFFIX_ECOSYSTEMS: tuple[tuple[str, str], ...] = (
    (".dockerfile", "containers"),
    (".containerfile", "containers"),
    (".gemspec", "ruby"),
    (".csproj", "dotnet"),
    (".fsproj", "dotnet"),
    (".vbproj", "dotnet"),
    (".sln", "dotnet"),
    (".tf", "terraform"),
    (".tfvars", "terraform"),
)

_VENDORED_DIR_NAMES = frozenset({"vendor", "node_modules", "third_party", "site-packages"})
_BINARY_DEP_SUFFIXES = (".whl", ".egg", ".gem", ".jar", ".tgz", ".so", ".dll", ".dylib")
_UNSUPPORTED_LOCK_HINT_RE = re.compile(
    r"(?:\.lockb?$|(?:^|[-_.])(?:deps?|dependencies|packages|modules|requirements)(?:[-_.]|$))",
    re.IGNORECASE,
)

DEPENDENCY_COVERAGE_BOUNDARY = (
    "Finite inventory covering known manifest/lockfile names, vendored paths/binaries, "
    "and Python AST imports against sys.stdlib_module_names; cannot guarantee discovery "
    "of dynamic imports, subprocess installs, or arbitrary custom build formats."
)

_ALLOWED_EXTENDED_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        (AgentRole.ATLAS.value, ReleaseRole.CARTOGRAPHER.value),
        (ReleaseRole.CARTOGRAPHER.value, AgentRole.ATLAS.value),
        (ReleaseRole.CARTOGRAPHER.value, AgentRole.SENTINEL.value),
        (AgentRole.SENTINEL.value, ReleaseRole.WARDEN.value),
        (ReleaseRole.WARDEN.value, ReleaseRole.INTEGRATOR.value),
        (ReleaseRole.WARDEN.value, AgentRole.ATLAS.value),
        (AgentRole.ATLAS.value, ReleaseRole.INTEGRATOR.value),
        (ReleaseRole.INTEGRATOR.value, AgentRole.ATLAS.value),
    }
)


class DependencyEvidence(BaseModel):
    """Independent dependency review evidence bound to an exact commit and manifest hashes."""

    model_config = ConfigDict(extra="forbid")

    commit_sha: str = Field(pattern=r"^[0-9a-fA-F]{7,40}$")
    status: DependencyReviewStatus
    reviewed_manifests: dict[str, str] = Field(default_factory=dict)
    reviewed_imports: list[str] = Field(default_factory=list)
    reviewer: str = Field(min_length=2, max_length=128)
    notes: list[str] = Field(default_factory=list, max_length=20)


class DependencyGateResult(BaseModel):
    """Structured outcome of dependency ecosystem discovery and review-evidence checking."""

    model_config = ConfigDict(extra="forbid")

    status: DependencyReviewStatus
    supported_manifests: dict[str, str] = Field(default_factory=dict)
    unsupported_manifests: list[str] = Field(default_factory=list)
    undeclared_imports: list[str] = Field(default_factory=list)
    manifest_hashes: dict[str, str] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)
    coverage_boundary: str = DEPENDENCY_COVERAGE_BOUNDARY


def _classify_manifest_ecosystem(rel_path: str) -> tuple[str | None, bool]:
    """Return (ecosystem, is_unsupported_hint) for *rel_path*."""
    path = Path(rel_path)
    lower_name = path.name.lower()
    parts_lower = {p.lower() for p in path.parts[:-1]}

    for ecosystem, names in SUPPORTED_ECOSYSTEM_MANIFESTS.items():
        if lower_name in names:
            return ecosystem, False
    if lower_name.startswith(("requirements", "constraints")):
        return "python", False
    if lower_name.startswith(("dockerfile.", "containerfile.")):
        return "containers", False
    for suffix, ecosystem in _SUPPORTED_SUFFIX_ECOSYSTEMS:
        if lower_name.endswith(suffix):
            return ecosystem, False

    if parts_lower & _VENDORED_DIR_NAMES or lower_name.endswith(_BINARY_DEP_SUFFIXES):
        return None, True
    if _UNSUPPORTED_LOCK_HINT_RE.search(lower_name):
        return None, True
    return None, False


def _local_python_modules(deliverable_files: Sequence[str]) -> set[str]:
    modules: set[str] = set()
    for name in deliverable_files:
        p = Path(name)
        if p.suffix == ".py":
            if p.stem != "__init__":
                modules.add(p.stem)
            if p.parts:
                modules.add(p.parts[0].removesuffix(".py"))
    return modules


def _find_non_stdlib_python_imports(
    deliverable_files: Sequence[str],
    snapshot_dir: Path | None,
) -> tuple[list[str], list[str]]:
    if snapshot_dir is None or not snapshot_dir.is_dir():
        return [], []
    local_mods = _local_python_modules(deliverable_files)
    stdlib = sys.stdlib_module_names
    external: set[str] = set()
    unparsed: list[str] = []
    for rel in sorted(deliverable_files):
        if not rel.endswith(".py"):
            continue
        try:
            target = resolve_workspace_path(rel, snapshot_dir)
            if target.stat().st_size > 1_000_000:
                unparsed.append(rel)
                continue
            tree = ast.parse(target.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            unparsed.append(rel)
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top and top not in stdlib and top not in local_mods:
                        external.add(top)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0 or not node.module:
                    continue
                top = node.module.split(".", 1)[0]
                if top and top not in stdlib and top not in local_mods:
                    external.add(top)
    return sorted(external), sorted(unparsed)


def evaluate_dependency_gate(
    deliverable_files: Sequence[str],
    *,
    commit_sha: str,
    snapshot_dir: Path | None = None,
    evidence: DependencyEvidence | None = None,
) -> DependencyGateResult:
    """Evaluate dependency coverage and independent review evidence fail-closed."""
    supported: dict[str, str] = {}
    unsupported: list[str] = []
    manifest_hashes: dict[str, str] = {}
    reasons: list[str] = []

    for name in sorted(deliverable_files):
        ecosystem, is_unsupported = _classify_manifest_ecosystem(name)
        if ecosystem is not None:
            supported[name] = ecosystem
            if snapshot_dir is not None and snapshot_dir.is_dir():
                path = resolve_workspace_path(name, snapshot_dir)
                if path.is_file():
                    with path.open("rb") as handle:
                        manifest_hashes[name] = hashlib.file_digest(handle, "sha256").hexdigest()
        elif is_unsupported:
            unsupported.append(name)

    undeclared_imports, unparsed_py = _find_non_stdlib_python_imports(
        deliverable_files, snapshot_dir
    )

    if unparsed_py:
        reasons.append(f"Unparseable or oversized Python source files: {unparsed_py}")
    if unsupported:
        reasons.append(f"Unsupported or vendored dependency artifacts detected: {unsupported}")
    if undeclared_imports and (
        evidence is None or not set(undeclared_imports).issubset(set(evidence.reviewed_imports))
    ):
        reasons.append(
            f"Non-stdlib Python imports lack independent review evidence: {undeclared_imports}"
        )

    if not supported and not unsupported and not undeclared_imports and not unparsed_py:
        return DependencyGateResult(
            status="VERIFIED",
            supported_manifests={},
            unsupported_manifests=[],
            undeclared_imports=[],
            manifest_hashes={},
            reasons=[
                "No recognized manifests, unsupported artifacts, or non-stdlib imports found."
            ],
        )

    if evidence is None:
        if supported:
            reasons.append("Independent dependency review evidence is missing for manifests.")
        return DependencyGateResult(
            status="UNKNOWN",
            supported_manifests=supported,
            unsupported_manifests=unsupported,
            undeclared_imports=undeclared_imports,
            manifest_hashes=manifest_hashes,
            reasons=reasons,
        )

    if evidence.commit_sha.lower() != commit_sha.lower():
        reasons.append("Dependency review evidence commit_sha does not match candidate commit.")
        return DependencyGateResult(
            status="UNKNOWN",
            supported_manifests=supported,
            unsupported_manifests=unsupported,
            undeclared_imports=undeclared_imports,
            manifest_hashes=manifest_hashes,
            reasons=reasons,
        )

    if evidence.status == "FAILED":
        reasons.append("Independent dependency review reported FAILED.")
        return DependencyGateResult(
            status="FAILED",
            supported_manifests=supported,
            unsupported_manifests=unsupported,
            undeclared_imports=undeclared_imports,
            manifest_hashes=manifest_hashes,
            reasons=reasons,
        )

    if evidence.status != "VERIFIED":
        reasons.append("Independent dependency review status is UNKNOWN.")
        return DependencyGateResult(
            status="UNKNOWN",
            supported_manifests=supported,
            unsupported_manifests=unsupported,
            undeclared_imports=undeclared_imports,
            manifest_hashes=manifest_hashes,
            reasons=reasons,
        )

    if unsupported or unparsed_py:
        return DependencyGateResult(
            status="UNKNOWN",
            supported_manifests=supported,
            unsupported_manifests=unsupported,
            undeclared_imports=undeclared_imports,
            manifest_hashes=manifest_hashes,
            reasons=reasons,
        )

    for rel in supported:
        expected_hash = manifest_hashes.get(rel)
        reviewed_hash = evidence.reviewed_manifests.get(rel)
        if reviewed_hash is None or (expected_hash is not None and reviewed_hash != expected_hash):
            reasons.append(f"Manifest '{rel}' lacks matching SHA-256 review evidence.")

    if reasons:
        return DependencyGateResult(
            status="UNKNOWN",
            supported_manifests=supported,
            unsupported_manifests=unsupported,
            undeclared_imports=undeclared_imports,
            manifest_hashes=manifest_hashes,
            reasons=reasons,
        )

    return DependencyGateResult(
        status="VERIFIED",
        supported_manifests=supported,
        unsupported_manifests=[],
        undeclared_imports=undeclared_imports,
        manifest_hashes=manifest_hashes,
        reasons=["All detected manifests and imports matched verified review evidence."],
    )


class ReleaseBlocked(RuntimeError):
    """A required review or evidence check did not approve the candidate."""


class ExtendedTeam:
    """Route additional requests through BAND without granting model tools."""

    def __init__(
        self,
        *,
        credentials: dict[ReleaseRole, AgentCredentialRecord],
        transports: dict[ReleaseRole, BandAgentTransport],
        verified_image: str,
    ) -> None:
        if set(credentials) != set(ReleaseRole) or set(transports) != set(ReleaseRole):
            raise ValueError("All three additional BAND seats are required.")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", verified_image):
            raise ValueError("The extended team requires a verified sandbox image ID.")
        self.credentials = credentials
        self.transports = transports
        self.verified_image = verified_image
        self._expected: dict[str, tuple[str, str, asyncio.Future[InboundBandMessage]]] = {}
        self._connected: list[ReleaseRole] = []
        self._journal: Path | None = None
        self.requirements: Requirements | None = None
        self.artifact: str | None = None
        self.budgets: dict[ReleaseRole, RunBudgetTracker] = {}

    @property
    def run_reserved(self) -> bool:
        return self._journal is not None

    def reserve_run(self, runner: ProductionRehearsalRunner) -> None:
        policy = runner.sandbox_controller.policy
        if not policy.allow_execution or policy.image != self.verified_image:
            raise ReleaseBlocked("The execution policy does not match the verified sandbox image.")
        ids = {*runner.role_to_id.values(), *(c.agent_id for c in self.credentials.values())}
        if len(ids) != 6:
            raise ReleaseBlocked("The rehearsal requires six distinct BAND identities.")
        journal = resolve_workspace_path(
            f".forgezero/reports/extended-{runner.config.run_id}.jsonl", runner.workspace_root
        )
        journal.parent.mkdir(parents=True, exist_ok=True)
        if runner.run_base_dir.exists():
            raise ReleaseBlocked("The run already has a workspace. Preserve it for review.")
        try:
            with journal.open("x", encoding="utf-8") as handle:
                handle.write('{"status":"STARTED"}\n')
        except FileExistsError as exc:
            raise ReleaseBlocked("The run already has a journal. Preserve it for review.") from exc
        self._journal = journal
        self.budgets = {role: RunBudgetTracker(runner.gateway.config) for role in ReleaseRole}

    async def start(self, runner: ProductionRehearsalRunner) -> None:
        for role, transport in self.transports.items():
            if not runner.allow_test_transport and not isinstance(transport, BandAgentTransport):
                raise ReleaseBlocked("An extended seat lacks the official BAND transport.")
            self._connected.append(role)
            if await transport.verify_identity() != self.credentials[role].agent_id:
                raise ReleaseBlocked(f"{role} failed BAND identity verification.")

            async def on_event(raw: object, seat: ReleaseRole = role) -> None:
                try:
                    event = parse_and_validate_event(raw, default_room_id=runner.room_id)
                except BandMessageError:
                    return
                self.receive(runner, self.credentials[seat].agent_id, event)

            await transport.connect_and_join_room(runner.room_id, on_message=on_event)

    async def close(self) -> bool:
        results = await asyncio.gather(
            *(self.transports[role].close() for role in self._connected), return_exceptions=True
        )
        self._connected.clear()
        return all(not isinstance(result, BaseException) for result in results)

    def record(self, status: str, **fields: object) -> None:
        if self._journal is not None:
            with self._journal.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"status": status, **fields}) + "\n")

    def receive(
        self, runner: ProductionRehearsalRunner, recipient: str, event: InboundBandMessage
    ) -> bool:
        marker = event.content.partition("\n")[2]
        if not marker.startswith(PREFIX):
            return False
        expected = self._expected.get(recipient)
        if expected is not None:
            sender, nonce, future = expected
            if (
                event.room_id == runner.room_id
                and event.sender_id == sender
                and recipient in event.mentions
                and marker.startswith(f"{PREFIX}{nonce}\n")
                and not future.done()
            ):
                future.set_result(event)
        return True

    async def _deliver(
        self,
        runner: ProductionRehearsalRunner,
        sender: AgentRole | ReleaseRole,
        recipients: Sequence[AgentRole | ReleaseRole],
        payload: str,
        deadline: float,
    ) -> str:
        if not recipients:
            raise ReleaseBlocked("Extended handoff requires at least one recipient.")
        for recipient in recipients:
            if (sender.value, recipient.value) not in _ALLOWED_EXTENDED_ROUTES:
                raise ReleaseBlocked(
                    f"Unauthorized extended handoff route {sender.value}->{recipient.value}."
                )
        ids = runner.role_to_id | {r: c.agent_id for r, c in self.credentials.items()}
        names = runner.role_to_name | {r: r.agent_name for r in ReleaseRole}
        transports = runner.transports | self.transports
        nonce = uuid.uuid4().hex
        safe = self._sanitize(runner, payload)
        message = " ".join(f"@{names[r]}" for r in recipients) + f"\n{PREFIX}{nonce}\n{safe}"
        if len(message.encode("utf-8")) > 16_384:
            raise ReleaseBlocked("The full handoff exceeds the BAND message size limit.")
        futures = {
            ids[recipient]: asyncio.get_running_loop().create_future() for recipient in recipients
        }
        self._expected.update({key: (ids[sender], nonce, f) for key, f in futures.items()})
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                message_id = await transports[sender].send_message(
                    runner.room_id, message, mention_ids=tuple(futures)
                )
                events = await asyncio.gather(*futures.values())
            if any(event.message_id != message_id or event.content != message for event in events):
                raise ReleaseBlocked(
                    "Received BAND delivery differs from the acknowledged handoff."
                )
        finally:
            for recipient in futures:
                self._expected.pop(recipient, None)
        self.record("DELIVERED", sender=sender.value, message_id=message_id)
        return events[0].content.split("\n", 2)[2]

    def _sanitize(self, runner: ProductionRehearsalRunner, payload: str) -> str:
        """Apply best-effort redaction; block high-confidence private keys and known secrets."""
        if has_private_key_material(payload):
            raise ReleaseBlocked("Outbound context contains private key material.")
        cleaned = sanitize_text(payload, runner.known_secrets)
        for secret in runner.known_secrets:
            if secret and len(secret) >= 8 and secret in cleaned:
                raise ReleaseBlocked("Known secret survived outbound redaction.")
        return cleaned

    async def _review[T: BaseModel](
        self,
        runner: ProductionRehearsalRunner,
        role: ReleaseRole,
        payload: str,
        schema: type[T],
        deadline: float,
    ) -> T:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            result = await runner.gateway.run(
                self._sanitize(runner, payload),
                session=ConversationSession(
                    session_id=f"{runner.config.run_id}-{role.value.lower()}",
                    system_prompt=MANDATES[role],
                ),
                output_type=schema,
                tools=None,
                budgets=(self.budgets[role], runner.room_budget),
            )
        return result.output

    async def analyze(
        self, runner: ProductionRehearsalRunner, specification: str, deadline: float
    ) -> str:
        prompt = await self._deliver(
            runner, AgentRole.ATLAS, [ReleaseRole.CARTOGRAPHER], specification, deadline
        )
        checklist = await self._review(
            runner, ReleaseRole.CARTOGRAPHER, prompt, Requirements, deadline
        )
        delivered = await self._deliver(
            runner,
            ReleaseRole.CARTOGRAPHER,
            [AgentRole.ATLAS, AgentRole.SENTINEL],
            checklist.model_dump_json(),
            deadline,
        )
        self.requirements = Requirements.model_validate_json(delivered)
        return delivered

    async def approve_release(
        self,
        runner: ProductionRehearsalRunner,
        *,
        audit: PostRunAuditResult,
        git: GitTools,
        snapshot: Path | None,
        commit: str,
        deadline: float,
        dependency_evidence: DependencyEvidence | None = None,
    ) -> None:
        if (
            not snapshot
            or not snapshot.is_dir()
            or not audit.passed
            or audit.verified_commit_sha != commit
            or not audit.git_clean
            or not audit.fresh_snapshot_pytest_ok
            or not audit.secret_scan_clean
            or not audit.cleanup_ok
        ):
            raise ReleaseBlocked("Exact-commit functional and sandbox evidence is incomplete.")
        dep_result = evaluate_dependency_gate(
            audit.deliverable_files,
            commit_sha=commit,
            snapshot_dir=snapshot,
            evidence=dependency_evidence,
        )
        artifact_dir = resolve_workspace_path(
            f".forgezero/reports/extended-artifacts/{runner.config.run_id}", runner.workspace_root
        )
        artifact_dir.parent.mkdir(parents=True, exist_ok=True)
        if artifact_dir.exists() or artifact_dir.is_symlink():
            raise ReleaseBlocked("A release artifact already exists for this run.")
        fingerprint = self._fingerprint(snapshot, audit.deliverable_files)
        usage = runner.room_budget.snapshot()
        controls = {
            "commit_sha": commit,
            "completed_sandbox_probe_image": self.verified_image,
            "configured_limits": {
                name: getattr(runner.sandbox_controller.policy, name)
                for name in (
                    "cpus",
                    "memory_mb",
                    "pids_limit",
                    "timeout_seconds",
                    "max_output_bytes",
                )
            },
            "pytest_passed": audit.fresh_snapshot_pytest_ok,
            "ruff_passed": audit.fresh_snapshot_ruff_ok,
            "cleanup_passed": audit.cleanup_ok,
            "secret_scan_passed": audit.secret_scan_clean,
            "artifact": artifact_dir.relative_to(runner.workspace_root).as_posix(),
            "artifact_sha256": fingerprint,
            "dependency_manifests": sorted(dep_result.supported_manifests),
            "dependency_review": dep_result.model_dump(mode="json"),
            "repository": runner.repo_dir.relative_to(runner.workspace_root).as_posix(),
            "usage": {
                "requests": usage.requests_attempted,
                "tokens": usage.total_tokens if usage.usage_complete else None,
                "estimated_cost_usd": usage.estimated_cost_usd,
            },
        }
        evidence_id = hashlib.sha256(json.dumps(controls, sort_keys=True).encode()).hexdigest()
        controls["evidence_id"] = evidence_id
        evidence = await self._deliver(
            runner, AgentRole.SENTINEL, [ReleaseRole.WARDEN], json.dumps(controls), deadline
        )
        warden = await self._review(runner, ReleaseRole.WARDEN, evidence, ReleaseVerdict, deadline)
        warden_result = await self._deliver(
            runner,
            ReleaseRole.WARDEN,
            [ReleaseRole.INTEGRATOR, AgentRole.ATLAS],
            warden.model_dump_json(),
            deadline,
        )
        if dep_result.status != "VERIFIED":
            raise ReleaseBlocked(
                f"Dependency review status is {dep_result.status}: "
                + "; ".join(dep_result.reasons or ["missing verified dependency evidence"])
            )
        self._require_approval(
            ReleaseVerdict.model_validate_json(warden_result), commit, evidence_id
        )
        request = await self._deliver(
            runner,
            AgentRole.ATLAS,
            [ReleaseRole.INTEGRATOR],
            json.dumps({"checks": controls, "warden": json.loads(warden_result)}),
            deadline,
        )
        decision = await self._review(
            runner, ReleaseRole.INTEGRATOR, request, ReleaseVerdict, deadline
        )
        delivered = await self._deliver(
            runner, ReleaseRole.INTEGRATOR, [AgentRole.ATLAS], decision.model_dump_json(), deadline
        )
        self._require_approval(ReleaseVerdict.model_validate_json(delivered), commit, evidence_id)
        commits = git.git_log(max_count=1).get("commits")
        if not commits or commits[0]["sha"] != commit or not git.git_status().get("clean"):
            raise ReleaseBlocked("The result checkout changed after independent verification.")
        pending = Path(tempfile.mkdtemp(prefix=".pending-", dir=artifact_dir.parent))
        result = git.export_commit_snapshot(commit, pending)
        if not result.get("ok") or result.get("file_count") != len(audit.deliverable_files):
            raise ReleaseBlocked("Could not export the exact approved Git artifact.")
        if self._fingerprint(pending, audit.deliverable_files) != fingerprint:
            raise ReleaseBlocked("The export differs from the independently tested artifact.")
        pending.rename(artifact_dir)
        self.artifact = str(controls["artifact"])
        self.record(
            "RELEASE_APPROVED",
            commit_sha=commit,
            artifact=self.artifact,
            artifact_sha256=fingerprint,
            evidence_id=evidence_id,
        )

    @staticmethod
    def _fingerprint(root: Path, files: list[str]) -> str:
        manifest = {}
        for name in sorted(files):
            path = resolve_workspace_path(name, root)
            with path.open("rb") as handle:
                manifest[name] = hashlib.file_digest(handle, "sha256").hexdigest()
        return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _require_approval(verdict: ReleaseVerdict, commit: str, evidence_id: str) -> None:
        if (
            verdict.verdict != "APPROVED"
            or verdict.commit_sha != commit
            or verdict.evidence_id != evidence_id
            or verdict.unresolved
        ):
            raise ReleaseBlocked("Review is blocked, rejected, or refers to different evidence.")
