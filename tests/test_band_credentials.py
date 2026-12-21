"""Unit tests for Phase 3 workspace-local agent credential storage."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from forgezero.band import (
    AgentCredentialRecord,
    BandAuthenticationError,
    BandRegistrationError,
    CredentialStore,
)


def test_credential_store_persists_separately_and_prevents_overwrite(tmp_path: Path) -> None:
    """Separate agent credentials persist atomically and refuse accidental overwrite."""
    store = CredentialStore(tmp_path)
    rec1 = AgentCredentialRecord(
        agent_name="forgezero_probe_sender",
        agent_id="agent-1",
        api_key=SecretStr("band_agent_key_1"),
        rest_url="https://app.band.ai",
    )
    rec2 = AgentCredentialRecord(
        agent_name="forgezero_probe_responder",
        agent_id="agent-2",
        api_key=SecretStr("band_agent_key_2"),
        rest_url="https://app.band.ai",
    )

    store.save_agent_credential(rec1)
    store.save_agent_credential(rec2)

    loaded1 = store.load_agent_credential("forgezero_probe_sender")
    loaded2 = store.load_agent_credential("forgezero_probe_responder")
    assert loaded1 is not None and loaded1.agent_id == "agent-1"
    assert loaded2 is not None and loaded2.agent_id == "agent-2"
    assert "band_agent_key_1" not in repr(loaded1)

    with pytest.raises(BandRegistrationError, match="already exists"):
        store.save_agent_credential(rec1, overwrite=False)


def test_corrupt_and_invalid_credential_records(tmp_path: Path) -> None:
    """Corrupt or incomplete credential files raise BandAuthenticationError."""
    store = CredentialStore(tmp_path)
    bad_path = store._secret_path("bad_agent")  # noqa: SLF001
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("{not json", encoding="utf-8")

    with pytest.raises(BandAuthenticationError):
        store.load_agent_credential("bad_agent")

    bad_path.write_text('{"agent_id": "a1"}', encoding="utf-8")
    with pytest.raises(BandAuthenticationError):
        store.load_agent_credential("bad_agent")


def test_gitignore_protects_forgezero_credential_dir() -> None:
    """Project .gitignore ignores .forgezero/ workspace credential storage."""
    gitignore = (Path.cwd() / ".gitignore").read_text(encoding="utf-8")
    assert ".forgezero/" in gitignore


def test_credential_store_protection_migration_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows, secrets use DPAPI without plaintext fallback; legacy migration is explicit."""
    import json
    import os

    from forgezero.band import credentials as cred_mod

    store = CredentialStore(tmp_path)
    secret_value = "band_synthetic_protect_canary_12345"
    rec = AgentCredentialRecord(
        agent_name="forgezero_protect_test",
        agent_id="agent-protect-1",
        api_key=SecretStr(secret_value),
        rest_url="https://app.band.ai",
    )
    store.save_agent_credential(rec)
    secret_path = store._secret_path("forgezero_protect_test")  # noqa: SLF001
    raw_disk = secret_path.read_text(encoding="utf-8")

    if os.name == "nt":
        assert secret_value not in raw_disk
        assert store.inspect_storage_scheme("forgezero_protect_test") == "windows_dpapi_v1"
        loaded = store.load_agent_credential("forgezero_protect_test")
        assert loaded is not None and loaded.api_key.get_secret_value() == secret_value

        # Corrupt DPAPI ciphertext fails closed without leaking secret
        payload = json.loads(raw_disk)
        payload["api_key_dpapi_b64"] = "AAAA"
        secret_path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(BandAuthenticationError):
            store.load_agent_credential("forgezero_protect_test")

        # DPAPI failure refuses silent plaintext fallback
        def boom(*_args: object, **_kwargs: object) -> bytes:
            raise OSError("dpapi_unavailable")

        monkeypatch.setattr(cred_mod, "_dpapi_protect", boom)
        fail_rec = AgentCredentialRecord(
            agent_name="forgezero_fail_closed",
            agent_id="agent-fail-1",
            api_key=SecretStr("band_synthetic_fail_canary_999"),
            rest_url="https://app.band.ai",
        )
        with pytest.raises(BandRegistrationError, match="OS-protected"):
            store.save_agent_credential(fail_rec, allow_plaintext_fallback=False)
        assert not store._secret_path("forgezero_fail_closed").exists()  # noqa: SLF001
        monkeypatch.undo()

    # Legacy plaintext record remains readable and requires explicit confirm_migrate=True
    legacy_path = store._secret_path("forgezero_legacy_test")  # noqa: SLF001
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(
        json.dumps(
            {
                "agent_name": "forgezero_legacy_test",
                "agent_id": "agent-legacy-1",
                "api_key": "band_synthetic_legacy_canary_123",
                "rest_url": "https://app.band.ai",
            }
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        os.chmod(legacy_path, 0o600)
    assert store.inspect_storage_scheme("forgezero_legacy_test") == "plaintext_legacy"
    loaded_legacy = store.load_agent_credential("forgezero_legacy_test")
    assert loaded_legacy is not None and loaded_legacy.agent_id == "agent-legacy-1"

    with pytest.raises(BandRegistrationError, match="confirm_migrate=True"):
        store.migrate_agent_credential("forgezero_legacy_test", confirm_migrate=False)

    new_scheme = store.migrate_agent_credential("forgezero_legacy_test", confirm_migrate=True)
    migrated = store.load_agent_credential("forgezero_legacy_test")
    assert migrated is not None
    assert migrated.api_key.get_secret_value() == "band_synthetic_legacy_canary_123"
    if os.name == "nt":
        assert new_scheme == "windows_dpapi_v1"
        assert "band_synthetic_legacy_canary_123" not in legacy_path.read_text(encoding="utf-8")

    # Unknown storage_scheme rejected
    bad_scheme = store._secret_path("forgezero_unknown_scheme")  # noqa: SLF001
    bad_scheme.write_text(
        json.dumps(
            {
                "agent_name": "forgezero_unknown_scheme",
                "agent_id": "agent-u",
                "rest_url": "https://app.band.ai",
                "storage_scheme": "future_unknown_v99",
                "api_key": "band_synthetic_unknown_123",
            }
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        os.chmod(bad_scheme, 0o600)
    with pytest.raises(BandAuthenticationError, match="Unsupported credential storage scheme"):
        store.load_agent_credential("forgezero_unknown_scheme")
