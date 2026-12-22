"""Production 3-agent team provisioning and BAND room coordinator."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from band.client.rest import AsyncRestClient, aclose_rest_client
from band_rest.human_api_chats.types.create_my_chat_room_request_chat import (
    CreateMyChatRoomRequestChat,
)
from band_rest.types.participant_request import ParticipantRequest

from forgezero.agents.handoffs import HandoffEnvelope
from forgezero.agents.roles import AgentIdentitySpec, AgentRole, default_team_specs
from forgezero.agents.runtime import HandoffTraceItem, ProductionAgentRuntime, TeamRunState
from forgezero.band.config import BandConfig, validate_band_config
from forgezero.band.credentials import AgentCredentialRecord, CredentialStore
from forgezero.band.errors import BandRoomError, sanitize_band_error
from forgezero.band.provisioning import (
    AgentProvisioningStatus,
    BandProvisioner,
    RegistrationState,
)
from forgezero.band.transport import BandAgentTransport
from forgezero.inference.budget import RunBudgetTracker
from forgezero.inference.gateway import InferenceGateway


@dataclass(frozen=True, slots=True)
class TeamRunResult:
    """Structured outcome of a coordinated 3-agent run."""

    state: TeamRunState
    room_id: str
    reason: str
    terminal_envelope: HandoffEnvelope | None
    trace: tuple[HandoffTraceItem, ...]
    clean_shutdown: bool


class TeamProvisioner:
    """Safely discovers, reconciles, and registers the 3 production BAND identities."""

    def __init__(
        self,
        band_config: BandConfig,
        store: CredentialStore,
        specs: dict[AgentRole, AgentIdentitySpec] | None = None,
        *,
        client_factory: Callable[[str, str], AsyncRestClient] | None = None,
    ) -> None:
        validate_band_config(band_config, require_user_key=False)
        self.band_config = band_config
        self.store = store
        self.specs = specs if specs is not None else default_team_specs()
        self.provisioner = BandProvisioner(band_config, store, client_factory=client_factory)
        self._client_factory = client_factory or (
            lambda api_key, base_url: AsyncRestClient(api_key=api_key, base_url=base_url)
        )

    async def status(self) -> tuple[dict[AgentRole, AgentProvisioningStatus], int]:
        """Read-only discovery of the 3 production roles and total remote agent count."""
        names = tuple(self.specs[r].agent_name for r in AgentRole)
        statuses_list = await self.provisioner.discover_agents(names, verify_auth=True)
        by_role = {role: status for role, status in zip(AgentRole, statuses_list, strict=True)}

        total_remote = 0
        if self.band_config.user_api_key is not None:
            client = self._client_factory(
                self.band_config.user_api_key.get_secret_value(),
                self.band_config.rest_url,
            )
            try:
                resp = await client.human_api_agents.list_my_agents()
                data = getattr(resp, "data", None)
                if isinstance(data, list):
                    total_remote = len(data)
            finally:
                if hasattr(client, "_client_wrapper"):
                    await aclose_rest_client(client)
                elif hasattr(client, "aclose"):
                    await client.aclose()
        return by_role, total_remote

    async def register_missing(
        self,
        *,
        confirm_production_agents: bool = False,
    ) -> dict[AgentRole, AgentProvisioningStatus]:
        """Register missing production agents ONLY when explicitly confirmed."""
        if not confirm_production_agents:
            raise ValueError(
                "Refusing to register production agents without confirm_production_agents=True."
            )
        results: dict[AgentRole, AgentProvisioningStatus] = {}
        for role in AgentRole:
            spec = self.specs[role]
            results[role] = await self.provisioner.register_agent(
                spec.agent_name,
                spec.description,
                dry_run=False,
            )
        return results

    async def ensure_factory_room(
        self,
        *,
        room_name: str = "ForgeZero Factory",
        allow_create: bool = False,
        require_fresh: bool = False,
        additional_agent_names: tuple[str, ...] = (),
    ) -> str:
        """Discover or explicitly create the dedicated production room with the 3 agents."""
        validate_band_config(self.band_config, require_user_key=True)
        if self.band_config.user_api_key is None:
            raise BandRoomError("Missing required BAND_USER_API_KEY.")

        creds: list[AgentCredentialRecord] = []
        for name in (*(self.specs[role].agent_name for role in AgentRole), *additional_agent_names):
            rec = self.store.load_agent_credential(name)
            if rec is None:
                raise BandRoomError(f"Missing local credential for '{name}'.")
            creds.append(rec)

        agent_ids = tuple(c.agent_id for c in creds)
        if len(set(agent_ids)) != len(agent_ids):
            raise BandRoomError("Room participants must use distinct BAND identities.")
        client = self._client_factory(
            self.band_config.user_api_key.get_secret_value(),
            self.band_config.rest_url,
        )
        try:
            room_id: str | None = None
            resp = await client.human_api_chats.list_my_chats()
            chats = getattr(resp, "data", None) or []
            for chat in chats:
                title = (
                    getattr(chat, "title", None)
                    or getattr(chat, "name", None)
                    or (chat.get("title") or chat.get("name") if isinstance(chat, dict) else None)
                )
                cid = getattr(chat, "id", None) or (
                    chat.get("id") if isinstance(chat, dict) else None
                )
                if title == room_name and isinstance(cid, str):
                    room_id = cid
                    break

            if room_id is not None and require_fresh:
                raise BandRoomError("A room with the requested fresh name already exists.")

            if room_id is None:
                if not allow_create:
                    raise BandRoomError(
                        f"Production room '{room_name}' not found and allow_create=False."
                    )
                created = await client.human_api_chats.create_my_chat_room(
                    chat=CreateMyChatRoomRequestChat(
                        title=room_name,
                        participants=[ParticipantRequest(participant_id=aid) for aid in agent_ids],
                    )
                )
                cdata = getattr(created, "data", None) or created
                room_id = getattr(cdata, "id", None) or (
                    cdata.get("id") if isinstance(cdata, dict) else None
                )
                if not isinstance(room_id, str) or not room_id:
                    raise BandRoomError("Created production room response missing room id.")

            part_resp = await client.human_api_participants.list_my_chat_participants(room_id)
            existing_parts = getattr(part_resp, "data", None) or []
            existing_ids: set[str] = set()
            for p in existing_parts:
                pid = (
                    getattr(p, "participant_id", None)
                    or getattr(p, "agent_id", None)
                    or getattr(p, "id", None)
                    or (
                        p.get("participant_id") or p.get("agent_id") or p.get("id")
                        if isinstance(p, dict)
                        else None
                    )
                )
                if isinstance(pid, str):
                    existing_ids.add(pid)

            for aid in agent_ids:
                if aid not in existing_ids:
                    await client.human_api_participants.add_my_chat_participant(
                        room_id,
                        participant=ParticipantRequest(participant_id=aid),
                    )
            return room_id
        except BandRoomError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BandRoomError(
                sanitize_band_error(
                    f"Factory room setup failed: {exc}",
                    secrets=(self.band_config.user_api_key.get_secret_value(),),
                )
            ) from exc
        finally:
            if hasattr(client, "_client_wrapper"):
                await aclose_rest_client(client)
            elif hasattr(client, "aclose"):
                await client.aclose()


class FactoryTeamCoordinator:
    """Lifecycle, roster, shared budget, and ATLAS approval-invariant coordinator."""

    def __init__(
        self,
        *,
        room_id: str,
        gateway: InferenceGateway,
        specs: dict[AgentRole, AgentIdentitySpec],
        credentials: dict[AgentRole, AgentCredentialRecord],
        transports: dict[AgentRole, BandAgentTransport | object],
        operator_sender_id: str | None = None,
        max_hops: int = 6,
        max_message_bytes: int = 16384,
        dedup_dir: Path | None = None,
    ) -> None:
        self.room_id = room_id
        self.gateway = gateway
        self.specs = specs
        self.credentials = credentials
        self.max_hops = max_hops
        self.room_budget = RunBudgetTracker(gateway.config)
        self.sentinel_approvals_by_correlation: dict[str, str] = {}
        self._trace: list[HandoffTraceItem] = []
        self._terminal_state: TeamRunState = TeamRunState.RUNNING
        self._terminal_reason: str = ""
        self._terminal_envelope: HandoffEnvelope | None = None
        self._done_event = asyncio.Event()

        peer_roster = {credentials[r].agent_id: r for r in AgentRole}
        role_to_id = {r: credentials[r].agent_id for r in AgentRole}
        role_to_name = {r: specs[r].agent_name for r in AgentRole}
        all_secrets = tuple(credentials[r].api_key.get_secret_value() for r in AgentRole)

        self.runtimes: dict[AgentRole, ProductionAgentRuntime] = {}
        for role in AgentRole:
            dedup_path = (
                dedup_dir / f"{specs[role].agent_name}_dedup.db" if dedup_dir is not None else None
            )
            self.runtimes[role] = ProductionAgentRuntime(
                spec=specs[role],
                agent_id=credentials[role].agent_id,
                transport=transports[role],  # type: ignore[arg-type]
                gateway=gateway,
                room_budget=self.room_budget,
                room_id=room_id,
                peer_roster=peer_roster,
                role_to_agent_id=role_to_id,
                role_to_agent_name=role_to_name,
                operator_sender_id=operator_sender_id,
                max_hops=max_hops,
                max_message_bytes=max_message_bytes,
                dedup_store_path=dedup_path,
                extra_secrets=all_secrets,
                on_sentinel_approved=self._record_sentinel_approval,
                has_sentinel_approval=lambda corr: corr in self.sentinel_approvals_by_correlation,
                on_terminal=self._record_terminal,
                on_trace=self._trace.append,
            )

    @classmethod
    def from_credentials(
        cls,
        *,
        band_config: BandConfig,
        room_id: str,
        gateway: InferenceGateway,
        store: CredentialStore,
        specs: dict[AgentRole, AgentIdentitySpec] | None = None,
        operator_sender_id: str | None = None,
        max_hops: int = 6,
    ) -> "FactoryTeamCoordinator":
        """Construct coordinator using real BandAgentTransport instances from CredentialStore."""
        resolved_specs = specs if specs is not None else default_team_specs()
        creds: dict[AgentRole, AgentCredentialRecord] = {}
        transports: dict[AgentRole, BandAgentTransport] = {}
        for role in AgentRole:
            rec = store.load_agent_credential(resolved_specs[role].agent_name)
            if rec is None:
                raise BandRoomError(
                    f"Missing local credential for '{resolved_specs[role].agent_name}'."
                )
            creds[role] = rec
            transports[role] = BandAgentTransport(band_config, rec)

        dedup_dir = store.base_dir / "state"
        return cls(
            room_id=room_id,
            gateway=gateway,
            specs=resolved_specs,
            credentials=creds,
            transports=transports,  # type: ignore[arg-type]
            operator_sender_id=operator_sender_id,
            max_hops=max_hops,
            max_message_bytes=band_config.max_message_bytes,
            dedup_dir=dedup_dir,
        )

    def _record_sentinel_approval(self, correlation_id: str, handoff_id: str) -> None:
        self.sentinel_approvals_by_correlation[correlation_id] = handoff_id

    def _record_terminal(
        self,
        state: TeamRunState,
        envelope: HandoffEnvelope | None,
        reason: str,
    ) -> None:
        if not self._done_event.is_set():
            self._terminal_state = state
            self._terminal_envelope = envelope
            self._terminal_reason = reason
            self._done_event.set()

    async def start_all(self) -> None:
        """Verify identities and connect all 3 production agents to BAND."""
        for role in AgentRole:
            await self.runtimes[role].start()

    async def stop_all(self) -> bool:
        """Close all 3 agent transports deterministically."""
        outcomes = await asyncio.gather(
            *(self.runtimes[role].stop() for role in AgentRole),
            return_exceptions=True,
        )
        return all(not isinstance(o, Exception) for o in outcomes)

    async def wait_until_terminal(self, *, timeout_seconds: float = 180.0) -> TeamRunResult:
        """Wait until a terminal team state is reached or timeout expires, then shut down."""
        clean = False
        try:
            await asyncio.wait_for(self._done_event.wait(), timeout=timeout_seconds)
        except TimeoutError:
            self._terminal_state = TeamRunState.TIMED_OUT
            self._terminal_reason = f"Team coordination timed out after {timeout_seconds}s."
        finally:
            clean = await self.stop_all()

        return TeamRunResult(
            state=self._terminal_state,
            room_id=self.room_id,
            reason=self._terminal_reason,
            terminal_envelope=self._terminal_envelope,
            trace=tuple(self._trace),
            clean_shutdown=clean,
        )


def summarize_provisioning(statuses: dict[AgentRole, AgentProvisioningStatus]) -> bool:
    """Return True if all 3 production roles are AUTHENTICATED."""
    return all(statuses[r].state == RegistrationState.AUTHENTICATED for r in AgentRole)
