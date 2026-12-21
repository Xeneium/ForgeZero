"""Production agent role definitions and identity specifications for ForgeZero."""

import re
from dataclasses import dataclass
from enum import StrEnum

_AGENT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,47}$")


class AgentRole(StrEnum):
    """The three specialized autonomous roles in ForgeZero."""

    ATLAS = "ATLAS"
    FORGE = "FORGE"
    SENTINEL = "SENTINEL"


@dataclass(frozen=True, slots=True)
class AgentIdentitySpec:
    """Identity and configuration metadata for one production agent role."""

    role: AgentRole
    display_name: str
    agent_name: str
    description: str
    default_max_output_tokens: int


def validate_agent_slug(agent_name: str) -> str:
    """Validate a BAND agent slug to prevent path traversal or invalid identifiers."""
    if not _AGENT_SLUG_RE.match(agent_name):
        raise ValueError(
            f"Invalid agent slug '{agent_name}': must match ^[a-z0-9][a-z0-9_-]{{2,47}}$."
        )
    return agent_name


def default_team_specs(
    *,
    atlas_name: str = "forgezero_atlas",
    forge_name: str = "forgezero_forge",
    sentinel_name: str = "forgezero_sentinel",
) -> dict[AgentRole, AgentIdentitySpec]:
    """Build and validate the default 3-agent production identity specifications."""
    names = (
        validate_agent_slug(atlas_name),
        validate_agent_slug(forge_name),
        validate_agent_slug(sentinel_name),
    )
    if len(set(names)) != 3:
        raise ValueError("ATLAS, FORGE, and SENTINEL must have distinct agent_name values.")

    return {
        AgentRole.ATLAS: AgentIdentitySpec(
            role=AgentRole.ATLAS,
            display_name="ATLAS",
            agent_name=atlas_name,
            description=(
                "ForgeZero Architect and Engineering Lead (planning, delegation, delivery)."
            ),
            default_max_output_tokens=1536,
        ),
        AgentRole.FORGE: AgentIdentitySpec(
            role=AgentRole.FORGE,
            display_name="FORGE",
            agent_name=forge_name,
            description="ForgeZero Software Implementation Engineer (builds and repairs).",
            default_max_output_tokens=2048,
        ),
        AgentRole.SENTINEL: AgentIdentitySpec(
            role=AgentRole.SENTINEL,
            display_name="SENTINEL",
            agent_name=sentinel_name,
            description=(
                "ForgeZero Independent Quality and Reliability Engineer (tests and verifies)."
            ),
            default_max_output_tokens=1536,
        ),
    }
