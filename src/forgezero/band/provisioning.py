"""Existing-agent discovery, safe registration, reconciliation, and identity verification."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from band.client.rest import AsyncRestClient, aclose_rest_client
from band_rest.types.agent_register_request import AgentRegisterRequest
from pydantic import SecretStr

from forgezero.band.config import BandConfig, validate_band_config
from forgezero.band.credentials import AgentCredentialRecord, CredentialStore
from forgezero.band.errors import (
    BandAuthenticationError,
    BandReconciliationError,
    BandRegistrationError,
    sanitize_band_error,
)

logger = logging.getLogger("forgezero.band.provisioning")


class RegistrationState(StrEnum):
    """Lifecycle states for BAND agent discovery and registration."""

    NOT_CONFIGURED = "NOT_CONFIGURED"
    DISCOVERED = "DISCOVERED"
    MISSING = "MISSING"
    REGISTERING = "REGISTERING"
    REGISTERED = "REGISTERED"
    CREDENTIALS_PERSISTED = "CREDENTIALS_PERSISTED"
    AUTHENTICATED = "AUTHENTICATED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class AgentProvisioningStatus:
    """Sanitized status record for a single BAND agent identity."""

    agent_name: str
    state: RegistrationState
    agent_id: str | None
    has_local_credential: bool
    authenticated: bool
    message: str


def _close_rest_sync_or_async(client: Any) -> Any:
    if hasattr(client, "_client_wrapper"):
        return aclose_rest_client(client)
    if hasattr(client, "aclose"):
        return client.aclose()
    return None


def _get_field(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _extract_registration_fields(response: Any) -> tuple[str, str]:
    """Extract (agent_id, api_key) from nested or flat BAND registration responses."""
    data = _get_field(response, "data") or response
    agent_obj = _get_field(data, "agent")
    creds_obj = _get_field(data, "credentials")

    agent_id = _get_field(agent_obj, "id") or _get_field(data, "id") or _get_field(data, "agent_id")
    api_key = (
        _get_field(creds_obj, "api_key")
        or _get_field(agent_obj, "api_key")
        or _get_field(data, "api_key")
    )

    if not isinstance(agent_id, str) or not agent_id:
        raise BandRegistrationError("Registration response missing agent identifier.")
    if not isinstance(api_key, str) or not api_key:
        raise BandRegistrationError("Registration response missing agent API key.")
    return agent_id, api_key


def _extract_agent_list(response: Any) -> list[Any]:
    data = _get_field(response, "data")
    if isinstance(data, list):
        return data
    if isinstance(response, list):
        return response
    agents = _get_field(data, "agents")
    if isinstance(agents, list):
        return agents
    return []


class BandProvisioner:
    """Safe BAND agent discovery, registration, reconciliation, and auth verification."""

    def __init__(
        self,
        config: BandConfig,
        store: CredentialStore,
        *,
        client_factory: Callable[[str, str], AsyncRestClient] | None = None,
    ) -> None:
        validate_band_config(config, require_user_key=False)
        self.config = config
        self.store = store
        self._client_factory = client_factory or (
            lambda api_key, base_url: AsyncRestClient(api_key=api_key, base_url=base_url)
        )

    def _require_user_key(self) -> str:
        validate_band_config(self.config, require_user_key=True)
        if self.config.user_api_key is None:
            raise RuntimeError("Missing required BAND_USER_API_KEY.")
        return self.config.user_api_key.get_secret_value()

    def _sanitize(self, text: str) -> str:
        secrets: list[str] = []
        if self.config.user_api_key is not None:
            secrets.append(self.config.user_api_key.get_secret_value())
        return sanitize_band_error(text, secrets=secrets)

    async def verify_agent_identity(
        self,
        agent_name: str,
        *,
        expected_agent_id: str | None = None,
    ) -> AgentProvisioningStatus:
        """Verify an agent's scoped credential against BAND's identity endpoint."""
        record = self.store.load_agent_credential(agent_name)
        if record is None:
            return AgentProvisioningStatus(
                agent_name=agent_name,
                state=RegistrationState.MISSING,
                agent_id=expected_agent_id,
                has_local_credential=False,
                authenticated=False,
                message="No local agent-scoped credential found.",
            )

        client = self._client_factory(record.api_key.get_secret_value(), self.config.rest_url)
        try:
            me_resp = await client.agent_api_identity.get_agent_me()
            me_data = _get_field(me_resp, "data") or me_resp
            remote_id = _get_field(me_data, "id")
            if not isinstance(remote_id, str) or not remote_id:
                raise BandAuthenticationError(
                    f"Identity verification for '{agent_name}' returned no agent id."
                )
            if remote_id != record.agent_id or (
                expected_agent_id is not None and remote_id != expected_agent_id
            ):
                raise BandAuthenticationError(
                    f"Agent identity mismatch for '{agent_name}': "
                    f"remote={remote_id} local={record.agent_id}."
                )
            return AgentProvisioningStatus(
                agent_name=agent_name,
                state=RegistrationState.AUTHENTICATED,
                agent_id=remote_id,
                has_local_credential=True,
                authenticated=True,
                message="Authenticated via agent_api_identity.get_agent_me().",
            )
        except BandAuthenticationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BandAuthenticationError(
                self._sanitize(f"Agent authentication failed for '{agent_name}': {exc}")
            ) from exc
        finally:
            coro = _close_rest_sync_or_async(client)
            if coro is not None:
                await coro

    async def discover_agents(
        self,
        agent_names: tuple[str, ...],
        *,
        verify_auth: bool = True,
    ) -> list[AgentProvisioningStatus]:
        """Discover remote agents using BAND_USER_API_KEY and reconcile with local store."""
        user_key = self._require_user_key()
        client = self._client_factory(user_key, self.config.rest_url)
        try:
            resp = await client.human_api_agents.list_my_agents()
            remote_agents = _extract_agent_list(resp)
        except Exception as exc:  # noqa: BLE001
            msg = self._sanitize(f"Failed to list remote BAND agents: {exc}")
            if "401" in msg or "unauthorized" in msg.lower():
                msg += (
                    " [Check: (a) revoked/expired BAND_USER_API_KEY, (b) stale process env var "
                    "overriding .env, (c) BOM/whitespace/quotes, or (d) key belonging to a "
                    "different BAND deployment.]"
                )
            raise BandRegistrationError(msg) from exc
        finally:
            coro = _close_rest_sync_or_async(client)
            if coro is not None:
                await coro

        by_name: dict[str, list[str]] = {}
        for item in remote_agents:
            name = _get_field(item, "name")
            aid = _get_field(item, "id")
            if isinstance(name, str) and isinstance(aid, str):
                by_name.setdefault(name, []).append(aid)

        results: list[AgentProvisioningStatus] = []
        for name in agent_names:
            matches = by_name.get(name, [])
            local = self.store.load_agent_credential(name)
            if len(matches) > 1:
                results.append(
                    AgentProvisioningStatus(
                        agent_name=name,
                        state=RegistrationState.RECONCILIATION_REQUIRED,
                        agent_id=matches[0],
                        has_local_credential=local is not None,
                        authenticated=False,
                        message=f"Duplicate remote registrations found ({len(matches)}).",
                    )
                )
            elif len(matches) == 0:
                results.append(
                    AgentProvisioningStatus(
                        agent_name=name,
                        state=RegistrationState.MISSING,
                        agent_id=None,
                        has_local_credential=local is not None,
                        authenticated=False,
                        message="Agent not found remotely.",
                    )
                )
            else:
                remote_id = matches[0]
                if local is None or local.agent_id != remote_id:
                    results.append(
                        AgentProvisioningStatus(
                            agent_name=name,
                            state=RegistrationState.RECONCILIATION_REQUIRED,
                            agent_id=remote_id,
                            has_local_credential=local is not None,
                            authenticated=False,
                            message="Remote agent exists but matching local credential is missing.",
                        )
                    )
                elif verify_auth:
                    try:
                        status = await self.verify_agent_identity(name, expected_agent_id=remote_id)
                        results.append(status)
                    except BandAuthenticationError as exc:
                        results.append(
                            AgentProvisioningStatus(
                                agent_name=name,
                                state=RegistrationState.RECONCILIATION_REQUIRED,
                                agent_id=remote_id,
                                has_local_credential=True,
                                authenticated=False,
                                message=str(exc),
                            )
                        )
                else:
                    results.append(
                        AgentProvisioningStatus(
                            agent_name=name,
                            state=RegistrationState.DISCOVERED,
                            agent_id=remote_id,
                            has_local_credential=True,
                            authenticated=False,
                            message="Discovered remotely with matching local credential.",
                        )
                    )
        return results

    async def register_agent(
        self,
        agent_name: str,
        description: str,
        *,
        dry_run: bool = True,
    ) -> AgentProvisioningStatus:
        """Register a diagnostic agent only if missing remotely and dry_run=False."""
        discovered = (await self.discover_agents((agent_name,), verify_auth=True))[0]
        if discovered.state == RegistrationState.AUTHENTICATED:
            return discovered
        if discovered.state == RegistrationState.RECONCILIATION_REQUIRED:
            raise BandReconciliationError(f"Cannot register '{agent_name}': {discovered.message}")
        if dry_run:
            return discovered

        user_key = self._require_user_key()
        client = self._client_factory(user_key, self.config.rest_url)
        try:
            resp = await client.human_api_agents.register_my_agent(
                agent=AgentRegisterRequest(name=agent_name, description=description)
            )
        except Exception as exc:  # noqa: BLE001
            raise BandRegistrationError(
                self._sanitize(f"Remote registration failed for '{agent_name}': {exc}")
            ) from exc
        finally:
            coro = _close_rest_sync_or_async(client)
            if coro is not None:
                await coro

        agent_id, api_key = _extract_registration_fields(resp)
        record = AgentCredentialRecord(
            agent_name=agent_name,
            agent_id=agent_id,
            api_key=SecretStr(api_key),
            rest_url=self.config.rest_url,
        )
        try:
            self.store.save_agent_credential(record, overwrite=False)
            self.store.save_registration_metadata(
                agent_name=agent_name,
                agent_id=agent_id,
                rest_url=self.config.rest_url,
                state=RegistrationState.CREDENTIALS_PERSISTED,
            )
        except Exception as exc:  # noqa: BLE001
            # Record sanitized recovery checkpoint without secret
            try:
                self.store.save_registration_metadata(
                    agent_name=agent_name,
                    agent_id=agent_id,
                    rest_url=self.config.rest_url,
                    state=RegistrationState.RECONCILIATION_REQUIRED,
                )
            except Exception as meta_exc:  # noqa: BLE001
                logger.debug("reconciliation checkpoint write failed: %s", type(meta_exc).__name__)
            raise BandReconciliationError(
                sanitize_band_error(
                    f"Remote agent '{agent_name}' ({agent_id}) registered, "
                    f"but local credential persistence failed: {exc}",
                    secrets=(user_key, api_key),
                )
            ) from exc

        return await self.verify_agent_identity(agent_name, expected_agent_id=agent_id)
