"""Unit tests for Phase 10 fail-closed BAND agent cleanup CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.band import cleanup_agents as mod


class _FakeAgentsApi:
    def __init__(self, agents: list[dict[str, str]]) -> None:
        self._agents = list(agents)
        self.deleted_ids: list[str] = []

    async def list_my_agents(self, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(data=list(self._agents))

    async def delete_my_agent(self, id: str, force: bool | None = None) -> SimpleNamespace:  # noqa: A002
        del force
        self.deleted_ids.append(id)
        self._agents = [a for a in self._agents if a["id"] != id]
        return SimpleNamespace(data={"deleted": True})


class _FakeParticipantsApi:
    def __init__(self, mapping: dict[str, list[dict[str, str]]] | None = None) -> None:
        self._mapping = mapping or {}

    async def list_my_chat_participants(self, room_id: str) -> SimpleNamespace:
        return SimpleNamespace(data=self._mapping.get(room_id, []))


class _FakeClient:
    def __init__(
        self,
        agents: list[dict[str, str]],
        participants: dict[str, list[dict[str, str]]] | None = None,
    ) -> None:
        self.human_api_agents = _FakeAgentsApi(agents)
        self.human_api_participants = _FakeParticipantsApi(participants)


def _sample_eight_agents() -> list[dict[str, str]]:
    return [
        {
            "id": "058108d8-1835-4069-90f9-f7a70c25d429",
            "name": "forgezero_atlas",
            "handle": "forgezero-atlas",
        },
        {
            "id": "a23366c9-1134-4fef-a2e9-34601e17f681",
            "name": "forgezero_forge",
            "handle": "forgezero-forge",
        },
        {
            "id": "5f6f36e1-23b9-4005-815c-68504ec1ed2a",
            "name": "forgezero_sentinel",
            "handle": "forgezero-sentinel",
        },
        {"id": "ab83d48a-5db6-4a34-8161-b29c0e42d01f", "name": "ATLAS", "handle": "atlas"},
        {"id": "c2c4aed9-63e1-4a14-98da-8242a7a2e0a0", "name": "FORGE", "handle": "forge"},
        {"id": "7bd3630f-2452-4077-a704-04c82d9373c9", "name": "SENTINEL", "handle": "sentinel"},
        {
            "id": "71ae2063-0d3f-47a7-b606-61829a3845cf",
            "name": "forgezero_probe_sender",
            "handle": "forgezero-probe-sender",
        },
        {
            "id": "a2660cc6-17e3-4551-8f00-7a1f596953da",
            "name": "forgezero_probe_responder",
            "handle": "forgezero-probe-responde",
        },
        {
            "id": "99999999-9999-9999-9999-999999999999",
            "name": "random_other_agent",
            "handle": "random",
        },
    ]


def test_dry_run_performs_zero_deletes_and_classifies_all_groups(tmp_path: Path) -> None:
    client = _FakeClient(_sample_eight_agents())
    report = asyncio.run(
        mod.execute_cleanup(workspace_root=tmp_path, client=client, confirm_delete=False)
    )
    assert client.human_api_agents.deleted_ids == []
    assert len(report["protected_agents"]) == 3
    assert len(report["delete_targets"]) == 5
    assert len(report["skipped_unknown"]) == 1
    assert report["skipped_unknown"][0]["name"] == "random_other_agent"


def test_hard_protection_refuses_to_delete_canonical_agents() -> None:
    protected = set(mod.PROTECTED_UUIDS)
    with pytest.raises(mod.CleanupSafetyError, match="HARD BLOCK"):
        mod._assert_safe_to_delete(
            {"name": "forgezero_atlas", "agent_id": "11111111-1111-1111-1111-111111111111"},
            protected,
        )
    with pytest.raises(mod.CleanupSafetyError, match="HARD BLOCK"):
        mod._assert_safe_to_delete(
            {"name": "ATLAS", "agent_id": "058108d8-1835-4069-90f9-f7a70c25d429"},
            protected,
        )
    with pytest.raises(mod.CleanupSafetyError, match="HARD BLOCK"):
        mod._assert_safe_to_delete(
            {"name": "unknown_agent", "agent_id": "22222222-2222-2222-2222-222222222222"},
            protected,
        )


def test_confirm_delete_removes_only_five_and_skips_unknown(tmp_path: Path) -> None:
    client = _FakeClient(_sample_eight_agents())
    report = asyncio.run(
        mod.execute_cleanup(workspace_root=tmp_path, client=client, confirm_delete=True)
    )
    assert len(report["deleted_agents"]) == 5
    assert report["failed_deletes"] == []
    remaining_names = {a["name"] for a in client.human_api_agents._agents}
    assert remaining_names == {
        "forgezero_atlas",
        "forgezero_forge",
        "forgezero_sentinel",
        "random_other_agent",
    }
    assert report["only_three_canonical_remain"] is False  # unknown agent skipped safely


def test_prune_local_probes_keeps_production_secrets_intact(tmp_path: Path) -> None:
    band_dir = tmp_path / ".forgezero" / "band"
    secrets_dir = band_dir / "secrets"
    secrets_dir.mkdir(parents=True)
    reg_data = {
        "agents": {
            "forgezero_atlas": {"agent_id": "058108d8-1835-4069-90f9-f7a70c25d429"},
            "forgezero_forge": {"agent_id": "a23366c9-1134-4fef-a2e9-34601e17f681"},
            "forgezero_sentinel": {"agent_id": "5f6f36e1-23b9-4005-815c-68504ec1ed2a"},
            "forgezero_probe_sender": {"agent_id": "71ae2063-0d3f-47a7-b606-61829a3845cf"},
            "forgezero_probe_responder": {"agent_id": "a2660cc6-17e3-4551-8f00-7a1f596953da"},
        }
    }
    (band_dir / "registry.json").write_text(json.dumps(reg_data), encoding="utf-8")
    for name in reg_data["agents"]:
        (secrets_dir / f"{name}.secret.json").write_text("{}", encoding="utf-8")

    dry = mod.prune_local_probe_credentials(tmp_path, dry_run=True)
    assert len(dry["removed_registry_entries"]) == 2
    assert (secrets_dir / "forgezero_probe_sender.secret.json").is_file()

    real = mod.prune_local_probe_credentials(tmp_path, dry_run=False)
    assert set(real["removed_registry_entries"]) == {
        "forgezero_probe_sender",
        "forgezero_probe_responder",
    }
    updated_reg = json.loads((band_dir / "registry.json").read_text(encoding="utf-8"))
    assert set(updated_reg["agents"].keys()) == {
        "forgezero_atlas",
        "forgezero_forge",
        "forgezero_sentinel",
    }
    assert not (secrets_dir / "forgezero_probe_sender.secret.json").exists()
    assert not (secrets_dir / "forgezero_probe_responder.secret.json").exists()
    for prod in ("forgezero_atlas", "forgezero_forge", "forgezero_sentinel"):
        assert (secrets_dir / f"{prod}.secret.json").is_file()
