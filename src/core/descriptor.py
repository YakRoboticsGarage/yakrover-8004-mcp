"""SDK-agnostic descriptor for on-chain registration.

``AgentDescriptor`` is the plain-data contract the registration layer operates on.
It carries already-resolved values (public endpoints, tool names, flattened bidding
terms) so registration depends on no robot-plugin types and no deployment env.

This module imports nothing project-specific on purpose: it is the seam between the
gateway (which builds a descriptor from its ``RobotPlugin``) and the on-chain
registration code (which consumes it). It moves to ``identity/models.py`` when the
identity layer is split out.
"""

from dataclasses import dataclass, field


@dataclass
class AgentDescriptor:
    """Everything the registration layer needs to register/update an agent.

    ``bidding_terms`` is a flat dict (or ``None`` to opt out of the marketplace) with
    keys ``min_price_cents`` (int), ``currency`` (str), and ``accepted_task_types``
    (list[str], internal vocabulary — translated to marketplace vocabulary on write).
    """

    name: str
    description: str
    robot_type: str
    fleet_provider: str = ""
    fleet_domain: str = ""
    image: str = ""
    mcp_endpoint: str = ""
    fleet_endpoint: str = ""
    tool_names: list[str] = field(default_factory=list)
    bidding_terms: dict | None = None
