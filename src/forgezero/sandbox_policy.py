"""Fail-closed sandbox policy definitions for ForgeZero."""

import re
from dataclasses import dataclass

from forgezero.paths import WorkspaceBoundaryError, resolve_workspace_path

DEFAULT_ALLOWED_OPERATIONS: tuple[str, ...] = ("python_version", "pytest", "ruff")
_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")

_FORBIDDEN_MOUNT_MARKERS: tuple[str, ...] = (
    "docker.sock",
    "docker_engine",
    ".env",
    ".git",
    ".venv",
    ".secret.json",
    ".secrets.json",
    "credentials.json",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".kdbx",
    ".dpapi",
    ".ovpn",
    ".netrc",
    ".pypirc",
    ".npmrc",
    "id_rsa",
    "id_ed25519",
    "~",
)


class SandboxConfigError(ValueError):
    """Raised when sandbox configuration violates required security invariants."""


@dataclass(frozen=True, slots=True)
class MountSpec:
    """Explicitly allowlisted host-to-container bind mount."""

    host_path: str
    container_path: str
    read_only: bool = True


@dataclass(frozen=True, slots=True)
class SandboxPolicy:
    """Conservative, CPU-only container sandbox policy (fail-closed by default)."""

    image: str = "forgezero-sandbox:phase1"
    platform: str = "linux/amd64"
    cpu_only: bool = True
    network_mode: str = "none"
    read_only_root: bool = True
    tmpfs_size_mb: int = 64
    user: str = "65532:65532"
    drop_all_capabilities: bool = True
    no_new_privileges: bool = True
    cpus: float = 1.0
    memory_mb: int = 512
    pids_limit: int = 64
    timeout_seconds: float = 30.0
    max_output_bytes: int = 65536
    allow_execution: bool = False
    allowed_operations: tuple[str, ...] = DEFAULT_ALLOWED_OPERATIONS


def is_privileged_user(user_spec: str | None) -> bool:
    """Return True if *user_spec* is empty, root, UID/GID 0 (incl. +0/00), or unexpanded $VAR."""
    if user_spec is None:
        return True
    cleaned = user_spec.strip()
    if not cleaned or "$" in cleaned:
        return True
    parts = cleaned.split(":", 1)
    for part in parts:
        entry = part.strip().lower()
        if not entry or entry == "root":
            return True
        if re.fullmatch(r"[+-]?[0-9]+", entry):
            try:
                if int(entry) == 0:
                    return True
            except ValueError:
                return True
    return False


def validate_policy(policy: SandboxPolicy) -> None:
    """Validate that *policy* satisfies all mandatory fail-closed controls."""
    if not policy.image or policy.image.startswith("-") or not _IMAGE_REF_RE.match(policy.image):
        raise SandboxConfigError(
            "Sandbox image must be a valid non-flag image reference without whitespace."
        )

    if not policy.platform.startswith("linux"):
        raise SandboxConfigError("Sandbox platform must target Linux containers.")

    if not policy.cpu_only:
        raise SandboxConfigError("GPU passthrough is prohibited; cpu_only must remain True.")

    if policy.network_mode != "none":
        raise SandboxConfigError(
            "Outbound network is prohibited by default; network_mode must be 'none'."
        )

    if not policy.read_only_root:
        raise SandboxConfigError("Root filesystem must be read-only (read_only_root=True).")

    if not (8 <= policy.tmpfs_size_mb <= 512):
        raise SandboxConfigError("tmpfs_size_mb must be between 8 and 512 MB.")

    if is_privileged_user(policy.user):
        raise SandboxConfigError("Sandbox container must run as a non-root user.")

    if not policy.drop_all_capabilities:
        raise SandboxConfigError("drop_all_capabilities must be True.")

    if not policy.no_new_privileges:
        raise SandboxConfigError("no_new_privileges must be True.")

    if not (0.25 <= policy.cpus <= 4.0):
        raise SandboxConfigError("cpus must be between 0.25 and 4.0.")

    if not (64 <= policy.memory_mb <= 4096):
        raise SandboxConfigError("memory_mb must be between 64 and 4096 MB.")

    if not (16 <= policy.pids_limit <= 512):
        raise SandboxConfigError("pids_limit must be between 16 and 512.")

    if not (1.0 <= policy.timeout_seconds <= 300.0):
        raise SandboxConfigError("timeout_seconds must be between 1.0 and 300.0 seconds.")

    if not (1024 <= policy.max_output_bytes <= 1_048_576):
        raise SandboxConfigError("max_output_bytes must be between 1024 and 1048576 bytes.")

    if not policy.allowed_operations:
        raise SandboxConfigError("allowed_operations must not be empty.")


def validate_mount(mount: MountSpec, project_root: str) -> MountSpec:
    """Validate that a requested bind mount stays inside *project_root* and is safe."""
    lowered = mount.host_path.lower()
    if any(marker in lowered for marker in _FORBIDDEN_MOUNT_MARKERS):
        raise SandboxConfigError(f"Mount '{mount.host_path}' references a forbidden path.")

    if not mount.container_path.startswith("/") or mount.container_path in {
        "/",
        "/var/run/docker.sock",
    }:
        raise SandboxConfigError(f"Invalid container mount target '{mount.container_path}'.")

    try:
        resolved = resolve_workspace_path(mount.host_path, project_root)
    except WorkspaceBoundaryError as exc:
        raise SandboxConfigError(str(exc)) from exc

    return MountSpec(
        host_path=str(resolved),
        container_path=mount.container_path,
        read_only=mount.read_only,
    )
