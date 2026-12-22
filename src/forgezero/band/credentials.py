"""Workspace-local, gitignored credential and metadata storage for BAND agents.

On Windows, newly saved (and explicitly migrated) agent API keys are encrypted
using current-user Windows DPAPI (`CryptProtectData` with `CRYPTPROTECT_UI_FORBIDDEN`)
without silent plaintext fallback. Legacy plaintext JSON records remain readable
for backward compatibility and are never automatically rotated or deleted.

On POSIX systems, credential files are created with mode 0o600 and group/other
permissions are rejected on load. Note: DPAPI does not defend against malicious
processes executing as the same Windows user, and POSIX 0o600 files remain
plaintext on disk unless an external OS keyring is used.
"""

import base64
import binascii
import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr

from forgezero.band.errors import BandAuthenticationError, BandRegistrationError
from forgezero.paths import WorkspaceBoundaryError, resolve_workspace_path

SCHEME_WINDOWS_DPAPI = "windows_dpapi_v1"
SCHEME_POSIX_MODE_0600 = "posix_file_0600_v1"
SCHEME_PLAINTEXT_LEGACY = "plaintext_legacy"

_CRYPTPROTECT_UI_FORBIDDEN = 0x01


@dataclass(frozen=True, slots=True)
class AgentCredentialRecord:
    """Scoped credential record for a single BAND agent."""

    agent_name: str
    agent_id: str
    api_key: SecretStr = field(repr=False)
    rest_url: str


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return path.is_symlink() or (is_junction is not None and is_junction(path))


def _dpapi_protect(plaintext: bytes, entropy: bytes) -> bytes:
    """Encrypt *plaintext* with current-user Windows DPAPI (UI forbidden)."""
    if os.name != "nt":
        raise OSError("Windows DPAPI is only available on Windows.")
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DataBlob(len(plaintext), in_buf)
    ent_blob = _DataBlob(len(entropy), ent_buf)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ForgeZero BAND Credential",
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData failed with error code {ctypes.get_last_error()}.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes) -> bytes:
    """Decrypt *ciphertext* with current-user Windows DPAPI (UI forbidden)."""
    if os.name != "nt":
        raise OSError("Windows DPAPI is only available on Windows.")
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DataBlob(len(ciphertext), in_buf)
    ent_blob = _DataBlob(len(entropy), ent_buf)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData failed with error code {ctypes.get_last_error()}.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _credential_entropy(agent_name: str) -> bytes:
    return f"forgezero-band-agent-cred-v1:{agent_name}".encode()


def _atomic_write_json(target: Path, payload: dict[str, object]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if _is_link_or_junction(target.parent) or _is_link_or_junction(target):
        raise BandRegistrationError("Refusing to write credential metadata through a link.")
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


_AGENT_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class CredentialStore:
    """Manages separated registration metadata and scoped agent secrets inside .forgezero/band."""

    def __init__(self, workspace_root: str | Path, store_rel_dir: str = ".forgezero/band") -> None:
        self.workspace_root = Path(workspace_root).resolve(strict=False)
        try:
            self.base_dir = resolve_workspace_path(store_rel_dir, self.workspace_root)
        except WorkspaceBoundaryError as exc:
            raise BandRegistrationError(str(exc)) from exc
        self.secrets_dir = self.base_dir / "secrets"
        self.registry_path = self.base_dir / "registry.json"

    def _validate_agent_name(self, agent_name: str) -> str:
        if not _AGENT_SLUG_RE.match(agent_name) or ".." in agent_name or agent_name.endswith("."):
            raise BandRegistrationError(f"Invalid agent name '{agent_name}'.")
        return agent_name

    def _secret_path(self, agent_name: str) -> Path:
        safe_name = self._validate_agent_name(agent_name)
        if _is_link_or_junction(self.base_dir) or _is_link_or_junction(self.secrets_dir):
            raise BandAuthenticationError("Credential directory cannot be a symlink or junction.")
        path = resolve_workspace_path(f"secrets/{safe_name}.secret.json", self.base_dir)
        if _is_link_or_junction(path):
            raise BandAuthenticationError(
                f"Credential file for '{safe_name}' cannot be a symlink or junction."
            )
        return path

    def inspect_storage_scheme(self, agent_name: str) -> str | None:
        """Return non-secret storage scheme name for *agent_name*, or None if absent."""
        path = self._secret_path(agent_name)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BandAuthenticationError(
                f"Failed to inspect credential record for '{agent_name}'."
            ) from exc
        if not isinstance(data, dict):
            return "invalid"
        scheme = data.get("storage_scheme")
        if scheme == SCHEME_WINDOWS_DPAPI:
            return SCHEME_WINDOWS_DPAPI
        if scheme == SCHEME_POSIX_MODE_0600:
            return SCHEME_POSIX_MODE_0600
        if "api_key" in data:
            return SCHEME_PLAINTEXT_LEGACY
        return "unknown"

    def _check_posix_permissions(self, path: Path, agent_name: str) -> None:
        if os.name == "nt":
            return
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise BandAuthenticationError(
                f"Credential file for '{agent_name}' has overly permissive mode {oct(mode)}; "
                "expected 0o600."
            )

    def load_registry_metadata(self) -> dict[str, dict[str, str]]:
        """Load non-secret registration metadata."""
        if not self.registry_path.is_file():
            return {}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BandRegistrationError(f"Corrupt registration metadata: {exc}") from exc
        if not isinstance(data, dict):
            raise BandRegistrationError("Registration metadata must be a JSON object.")
        return data

    def save_registration_metadata(
        self,
        *,
        agent_name: str,
        agent_id: str,
        rest_url: str,
        state: str,
    ) -> None:
        """Persist non-secret registration state atomically."""
        safe_name = self._validate_agent_name(agent_name)
        registry = self.load_registry_metadata()
        registry[safe_name] = {
            "agent_id": agent_id,
            "rest_url": rest_url,
            "state": state,
        }
        _atomic_write_json(self.registry_path, registry)  # type: ignore[arg-type]

    def load_agent_credential(self, agent_name: str) -> AgentCredentialRecord | None:
        """Load and validate an agent-scoped credential record if present."""
        path = self._secret_path(agent_name)
        if not path.is_file():
            return None
        self._check_posix_permissions(path, agent_name)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BandAuthenticationError(
                f"Failed to read credential record for '{agent_name}': {type(exc).__name__}."
            ) from exc

        if not isinstance(data, dict):
            raise BandAuthenticationError(f"Invalid credential record for '{agent_name}'.")

        agent_id = data.get("agent_id")
        rest_url = data.get("rest_url")
        if (
            not isinstance(agent_id, str)
            or not agent_id
            or not isinstance(rest_url, str)
            or not rest_url
        ):
            raise BandAuthenticationError(f"Incomplete credential record for '{agent_name}'.")

        scheme = data.get("storage_scheme")
        if scheme == SCHEME_WINDOWS_DPAPI:
            encoded_blob = data.get("api_key_dpapi_b64")
            if not isinstance(encoded_blob, str) or not encoded_blob:
                raise BandAuthenticationError(
                    f"Incomplete DPAPI credential record for '{agent_name}'."
                )
            if os.name != "nt":
                raise BandAuthenticationError(
                    f"DPAPI-protected credential for '{agent_name}' requires Windows."
                )
            try:
                cipher = base64.b64decode(encoded_blob.encode("ascii"), validate=True)
                raw_bytes = _dpapi_unprotect(cipher, _credential_entropy(agent_name))
                api_key = raw_bytes.decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, OSError) as exc:
                raise BandAuthenticationError(
                    f"Failed to decrypt credential record for '{agent_name}': {type(exc).__name__}."
                ) from exc
        elif scheme in (None, SCHEME_PLAINTEXT_LEGACY, SCHEME_POSIX_MODE_0600):
            api_key = data.get("api_key")
            if not isinstance(api_key, str) or not api_key:
                raise BandAuthenticationError(f"Incomplete credential record for '{agent_name}'.")
        else:
            raise BandAuthenticationError(
                f"Unsupported credential storage scheme for '{agent_name}'."
            )

        return AgentCredentialRecord(
            agent_name=agent_name,
            agent_id=agent_id,
            api_key=SecretStr(api_key),
            rest_url=rest_url,
        )

    def save_agent_credential(
        self,
        record: AgentCredentialRecord,
        *,
        overwrite: bool = False,
        allow_plaintext_fallback: bool = False,
    ) -> None:
        """Atomically persist an agent-scoped credential with OS protection where available."""
        safe_name = self._validate_agent_name(record.agent_name)
        path = self._secret_path(safe_name)
        if path.exists() and not overwrite:
            existing = self.load_agent_credential(safe_name)
            if existing is not None:
                raise BandRegistrationError(
                    f"Credential record for '{safe_name}' already exists; refusing to overwrite."
                )

        raw_key = record.api_key.get_secret_value().strip()
        if not record.agent_id or not raw_key:
            raise BandRegistrationError("Cannot persist empty agent_id or api_key.")
        if "\x00" in record.agent_id or "\x00" in record.rest_url or "\x00" in raw_key:
            raise BandRegistrationError("Credential fields must not contain NUL bytes.")

        payload: dict[str, object]
        if os.name == "nt":
            try:
                cipher = _dpapi_protect(raw_key.encode("utf-8"), _credential_entropy(safe_name))
                payload = {
                    "agent_name": safe_name,
                    "agent_id": record.agent_id,
                    "rest_url": record.rest_url,
                    "storage_scheme": SCHEME_WINDOWS_DPAPI,
                    "api_key_dpapi_b64": base64.b64encode(cipher).decode("ascii"),
                }
            except OSError as exc:
                if not allow_plaintext_fallback:
                    raise BandRegistrationError(
                        f"OS-protected credential storage failed for '{safe_name}': "
                        f"{type(exc).__name__}."
                    ) from exc
                payload = {
                    "agent_name": safe_name,
                    "agent_id": record.agent_id,
                    "api_key": raw_key,
                    "rest_url": record.rest_url,
                    "storage_scheme": SCHEME_PLAINTEXT_LEGACY,
                }
        else:
            payload = {
                "agent_name": safe_name,
                "agent_id": record.agent_id,
                "api_key": raw_key,
                "rest_url": record.rest_url,
                "storage_scheme": SCHEME_POSIX_MODE_0600,
            }
        _atomic_write_json(path, payload)

    def migrate_agent_credential(
        self,
        agent_name: str,
        *,
        confirm_migrate: bool = False,
    ) -> str:
        """Explicitly re-save an existing legacy credential using current OS protection."""
        if not confirm_migrate:
            raise BandRegistrationError(
                "Refusing to migrate credential without confirm_migrate=True."
            )
        current_scheme = self.inspect_storage_scheme(agent_name)
        if current_scheme is None:
            raise BandAuthenticationError(f"No credential record found for '{agent_name}'.")
        if current_scheme == SCHEME_WINDOWS_DPAPI:
            return current_scheme
        record = self.load_agent_credential(agent_name)
        if record is None:
            raise BandAuthenticationError(f"No credential record found for '{agent_name}'.")
        self.save_agent_credential(record, overwrite=True, allow_plaintext_fallback=False)
        return self.inspect_storage_scheme(agent_name) or "unknown"
