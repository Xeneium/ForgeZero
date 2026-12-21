"""Unit tests for Phase 3 BAND agent discovery, registration, and reconciliation."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from forgezero.band import (
    AgentCredentialRecord,
    BandAuthenticationError,
    BandConfig,
    BandProvisioner,
    BandReconciliationError,
    BandRegistrationError,
    CredentialStore,
    RegistrationState,
)


class _FakeRestClient:
    def __init__(
        self,
        *,
        remote_agents: list[dict[str, str]] | None = None,
        register_resp: object = None,
        me_resp: object = None,
        me_exc: Exception | None = None,
    ) -> None:
        self.register_called = 0
        self.human_api_agents = SimpleNamespace(
            list_my_agents=self._list_my_agents,
            register_my_agent=self._register_my_agent,
        )
        self.agent_api_identity = SimpleNamespace(get_agent_me=self._get_agent_me)
        self._remote_agents = remote_agents or []
        self._register_resp = register_resp
        self._me_resp = me_resp
        self._me_exc = me_exc

    async def _list_my_agents(self, **kwargs: object) -> object:
        return SimpleNamespace(data=self._remote_agents)

    async def _register_my_agent(self, **kwargs: object) -> object:
        self.register_called += 1
        return self._register_resp

    async def _get_agent_me(self) -> object:
        if self._me_exc is not None:
            raise self._me_exc
        return self._me_resp

    async def aclose(self) -> None:
        return None


def _cfg() -> BandConfig:
    return BandConfig(user_api_key=SecretStr("band_synthetic_user_key_123"))


def test_dry_run_performs_no_remote_mutation(tmp_path: Path) -> None:
    """Dry-run discovery never calls register_my_agent."""
    fake = _FakeRestClient(remote_agents=[])
    store = CredentialStore(tmp_path)
    prov = BandProvisioner(_cfg(), store, client_factory=lambda *a: fake)  # type: ignore[arg-type]

    status = asyncio.run(prov.register_agent("forgezero_probe_sender", "desc", dry_run=True))
    assert status.state == RegistrationState.MISSING
    assert fake.register_called == 0


def test_nested_registration_response_parsed_and_authenticated(tmp_path: Path) -> None:
    """Nested data.agent.id / data.credentials.api_key response persists and authenticates."""
    reg_resp = {
        "data": {
            "agent": {"id": "agent-nested-1"},
            "credentials": {"api_key": "band_agent_secret_1"},
        }
    }
    me_resp = {"data": {"id": "agent-nested-1"}}
    fake = _FakeRestClient(remote_agents=[], register_resp=reg_resp, me_resp=me_resp)
    store = CredentialStore(tmp_path)
    prov = BandProvisioner(_cfg(), store, client_factory=lambda *a: fake)  # type: ignore[arg-type]

    status = asyncio.run(prov.register_agent("forgezero_probe_sender", "desc", dry_run=False))
    assert status.state == RegistrationState.AUTHENTICATED
    assert status.agent_id == "agent-nested-1"
    assert status.authenticated is True
    assert fake.register_called == 1


def test_remote_without_local_credential_requires_reconciliation(tmp_path: Path) -> None:
    """Existing remote agent without matching local credential reports RECONCILIATION_REQUIRED."""
    fake = _FakeRestClient(
        remote_agents=[{"id": "agent-existing-1", "name": "forgezero_probe_sender"}]
    )
    store = CredentialStore(tmp_path)
    prov = BandProvisioner(_cfg(), store, client_factory=lambda *a: fake)  # type: ignore[arg-type]

    statuses = asyncio.run(prov.discover_agents(("forgezero_probe_sender",)))
    assert statuses[0].state == RegistrationState.RECONCILIATION_REQUIRED
    with pytest.raises(BandReconciliationError):
        asyncio.run(prov.register_agent("forgezero_probe_sender", "desc", dry_run=False))
    assert fake.register_called == 0


def test_failed_local_persistence_records_recovery_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If local save fails after remote registration, a sanitized checkpoint is saved."""
    reg_resp = {"data": {"agent": {"id": "agent-99"}, "credentials": {"api_key": "band_key_99"}}}
    fake = _FakeRestClient(remote_agents=[], register_resp=reg_resp)
    store = CredentialStore(tmp_path)

    def fail_save(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "save_agent_credential", fail_save)
    prov = BandProvisioner(_cfg(), store, client_factory=lambda *a: fake)  # type: ignore[arg-type]

    with pytest.raises(BandReconciliationError, match="agent-99"):
        asyncio.run(prov.register_agent("forgezero_probe_sender", "desc", dry_run=False))

    meta = store.load_registry_metadata()
    assert meta["forgezero_probe_sender"]["agent_id"] == "agent-99"
    assert meta["forgezero_probe_sender"]["state"] == RegistrationState.RECONCILIATION_REQUIRED


def test_missing_fields_and_identity_mismatch_rejected(tmp_path: Path) -> None:
    """Malformed registration responses and identity mismatches fail closed."""
    fake_bad_reg = _FakeRestClient(remote_agents=[], register_resp={"data": {"agent": {}}})
    store = CredentialStore(tmp_path)
    prov = BandProvisioner(_cfg(), store, client_factory=lambda *a: fake_bad_reg)  # type: ignore[arg-type]
    with pytest.raises(BandRegistrationError):
        asyncio.run(prov.register_agent("forgezero_probe_sender", "desc", dry_run=False))

    store.save_agent_credential(
        AgentCredentialRecord(
            agent_name="forgezero_probe_sender",
            agent_id="expected-id",
            api_key=SecretStr("band_key_1"),
            rest_url="https://app.band.ai",
        )
    )
    fake_mismatch = _FakeRestClient(me_resp={"data": {"id": "wrong-id"}})
    prov2 = BandProvisioner(_cfg(), store, client_factory=lambda *a: fake_mismatch)  # type: ignore[arg-type]
    with pytest.raises(BandAuthenticationError, match="mismatch"):
        asyncio.run(prov2.verify_agent_identity("forgezero_probe_sender"))
