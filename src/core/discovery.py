"""On-chain robot discovery via ERC-8004 identity registry.

Queries the Ethereum Sepolia blockchain for robot agents registered with
the ``category=robot`` metadata key. Provides both a standalone query
function (``discover_robots``) and an MCP tool registrar
(``register_discovery_tools``) so LLMs can discover robots at runtime.
"""

import os

import requests
from agent0_sdk import SDK
from dotenv import load_dotenv
from fastmcp import FastMCP

from core.chains import CHAIN_NAMES, get_chain

load_dotenv()

IPFS_GATEWAY = "https://ipfs.io/ipfs/"


def _get_sdk(chain: str | None = None) -> SDK:
    """Create a read-only SDK instance for on-chain queries.

    No signer needed — discovery is read-only.

    Args:
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the
               ``CHAIN`` env var or ``eth-sepolia``. ``RPC_URL`` in ``.env``
               overrides the RPC only when no explicit chain is given.
    """
    chain_cfg = get_chain(chain)
    # RPC_URL only overrides the RPC when no explicit chain was requested.
    rpc_url = (os.getenv("RPC_URL") if chain is None else None) or chain_cfg["rpc"]
    return SDK(
        chainId=chain_cfg["chain_id"],
        rpcUrl=rpc_url,
    )


def _parse_bidding_terms(metadata: dict) -> dict | None:
    """Parse bidding terms from the flat metadata dict in an IPFS agent card.

    Returns a structured dict if ``min_bid_price`` is present, else ``None``.
    ``min_bid_price`` is kept in cents (integer) to match ``BiddingTerms``.
    ``task_categories`` uses marketplace vocabulary (``env_sensing``,
    ``visual_inspection``).
    """
    if "min_bid_price" not in metadata:
        return None
    try:
        min_bid_price = int(metadata["min_bid_price"])
    except (TypeError, ValueError):
        return None
    currencies_raw = metadata.get("accepted_currencies", "usd")
    categories_raw = metadata.get("task_categories", "")
    return {
        "min_bid_price": min_bid_price,
        "accepted_currencies": [c.strip() for c in currencies_raw.split(",") if c.strip()],
        "task_categories": [t.strip() for t in categories_raw.split(",") if t.strip()],
    }


def _fetch_ipfs_mcp_meta(sdk: SDK, agent_id_int: int) -> dict:
    """Fetch MCP service metadata from IPFS (bypasses subgraph lag).

    Returns a dict with ``mcpTools``, ``fleetEndpoint``, and optionally
    ``biddingTerms`` keys (any may be absent if not stored).
    """
    try:
        uri = sdk.identity_registry.functions.tokenURI(agent_id_int).call()
        if not uri or not uri.startswith("ipfs://"):
            return {}
        cid = uri.replace("ipfs://", "")
        resp = requests.get(f"{IPFS_GATEWAY}{cid}", timeout=10)
        resp.raise_for_status()
        data = resp.json()
        result: dict = {}
        if data.get("name"):
            result["name"] = data["name"]
        for svc in data.get("services", []):
            if svc.get("name") == "MCP":
                result["mcpEndpoint"] = svc.get("endpoint")
                result["mcpTools"] = svc.get("mcpTools", [])
                result["fleetEndpoint"] = svc.get("fleetEndpoint")
                break
        bidding_terms = _parse_bidding_terms(data.get("metadata", {}))
        if bidding_terms is not None:
            result["biddingTerms"] = bidding_terms
        return result
    except Exception:
        pass
    return {}


def _read_robot_entry(
    sdk: SDK,
    agent_id_int: int,
    *,
    agent_id_str: str,
    name: str | None = None,
    tools: list | None = None,
) -> dict | None:
    """Build a discovery entry for one agent from on-chain + IPFS data.

    Returns ``None`` if the agent is not a ``category=robot`` agent. ``name`` and
    ``tools`` may be passed from a search summary; missing values fall back to the
    IPFS agent card.
    """
    # Only include agents with category=robot
    meta_category = sdk.identity_registry.functions.getMetadata(agent_id_int, "category").call()
    if meta_category != b"robot":
        return None

    rtype = sdk.identity_registry.functions.getMetadata(agent_id_int, "robot_type").call()
    provider = sdk.identity_registry.functions.getMetadata(agent_id_int, "fleet_provider").call()
    fleet = sdk.identity_registry.functions.getMetadata(agent_id_int, "fleet_domain").call()

    ipfs_meta = _fetch_ipfs_mcp_meta(sdk, agent_id_int)
    if not tools:
        tools = ipfs_meta.get("mcpTools", [])

    entry: dict = {
        "agent_id": agent_id_str,
        "name": name or ipfs_meta.get("name") or "",
        "robot_type": rtype.decode() if rtype else "unknown",
        "fleet_provider": provider.decode() if provider else "",
        "fleet_domain": fleet.decode() if fleet else "",
        "mcp_endpoint": ipfs_meta.get("mcpEndpoint"),
        "mcp_tools": tools,
        "fleet_endpoint": ipfs_meta.get("fleetEndpoint"),
    }
    if "biddingTerms" in ipfs_meta:
        entry["bidding_terms"] = ipfs_meta["biddingTerms"]
    return entry


def discover_robot_by_id(agent_id_int: int, chain: str | None = None) -> dict | None:
    """Look up a single agent directly on-chain by numeric ID.

    Bypasses the (possibly stale) search index — useful right after registration.
    Returns the same entry shape as ``discover_robots`` items, or ``None`` if the
    agent is not registered as a ``category=robot`` agent.

    Args:
        agent_id_int: Numeric agent ID on the identity registry (e.g. 5439).
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the ``CHAIN`` env
               var or ``eth-sepolia``.
    """
    chain_cfg = get_chain(chain)
    sdk = _get_sdk(chain)
    return _read_robot_entry(
        sdk,
        agent_id_int,
        agent_id_str=f"{chain_cfg['chain_id']}:{agent_id_int}",
    )


def discover_robots(
    robot_type: str | None = None,
    fleet_provider: str | None = None,
    chain: str | None = None,
) -> list[dict]:
    """Query the on-chain registry for robot agents.

    Args:
        robot_type: Filter by robot type (e.g. "differential_drive", "quadrotor").
        fleet_provider: Filter by fleet operator (e.g. "yakrover").
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the
               ``CHAIN`` env var or ``eth-sepolia``.

    Returns:
        List of dicts, one per matching robot, with keys: ``agent_id``,
        ``name``, ``robot_type``, ``fleet_provider``, ``fleet_domain``,
        ``mcp_endpoint``, ``mcp_tools``, and ``fleet_endpoint``.
    """
    sdk = _get_sdk(chain)
    results = sdk.searchAgents(hasMetadataKey="category")
    robots = []

    for agent in results:
        agent_id_str = agent.get("agentId") if isinstance(agent, dict) else agent.agentId
        agent_id_int = int(str(agent_id_str).split(":")[-1])

        name = agent.get("name") if isinstance(agent, dict) else agent.name
        tools = agent.get("mcpTools", []) if isinstance(agent, dict) else getattr(agent, "mcpTools", [])

        entry = _read_robot_entry(
            sdk, agent_id_int, agent_id_str=agent_id_str, name=name, tools=tools
        )
        if entry is None:
            continue

        if robot_type and entry["robot_type"] != robot_type:
            continue
        if fleet_provider and entry["fleet_provider"] != fleet_provider:
            continue

        robots.append(entry)

    return robots


def register_discovery_tools(
    mcp: FastMCP,
    mounted_robots: dict[str, str] | None = None,
) -> None:
    """Register robot discovery as MCP tools for LLM consumption.

    Args:
        mcp: The FastMCP server to register tools on.
        mounted_robots: Map of plugin name → local MCP endpoint path
                        (e.g. {"tumbller": "/tumbller/mcp"}).
                        Used to enrich discovery results with local URLs.
    """
    _mounted = mounted_robots or {}

    @mcp.tool
    async def discover_robot_agents(
        robot_type: str | None = None,
        fleet_provider: str | None = None,
        chain: str | None = None,
    ) -> dict:
        """Discover robot agents registered on the ERC-8004 identity registry.

        Searches an EVM blockchain for physical robots that have been registered
        as on-chain agents. Returns their capabilities (MCP tools),
        classification (robot_type), fleet information, and — if the robot is
        running on this gateway — the local MCP endpoint URL.

        Args:
            robot_type: Filter by robot type (e.g. "differential_drive",
                        "quadrotor"). Pass None to return all types.
            fleet_provider: Filter by fleet operator (e.g. "yakrover").
                           Pass None to return all providers.
            chain: EVM chain to search. One of: "eth-sepolia",
                   "eth-mainnet", "base-sepolia", "base-mainnet". Defaults
                   to the gateway's configured chain (CHAIN env var) or
                   eth-sepolia.

        Returns:
            A dict with a "robots" list, each entry containing:
            - agent_id: On-chain identifier
            - name: Human-readable robot name
            - robot_type: Locomotion/form-factor classification
            - fleet_provider: Organization operating the robot
            - fleet_domain: Regional fleet grouping
            - mcp_endpoint: Public MCP URL (from IPFS metadata), or null
            - mcp_tools: List of MCP tool names the robot exposes
            - fleet_endpoint: Public fleet MCP URL (from IPFS metadata),
                              or null if not stored
            - local_endpoint: MCP endpoint path on this gateway
                              (e.g. "/tumbller/mcp"), or null if not local
            - bidding_terms: Marketplace pricing dict (min_bid_price in cents,
                             accepted_currencies, task_categories), or absent
                             if the robot is not in the marketplace

            On invalid chain: returns {"error": "...", "valid_chains": [...]}
        """
        if chain is not None and chain not in CHAIN_NAMES:
            return {
                "error": f"Unknown chain '{chain}'.",
                "valid_chains": CHAIN_NAMES,
            }
        robots = discover_robots(robot_type=robot_type, fleet_provider=fleet_provider, chain=chain)

        for robot in robots:
            matched_endpoint = None
            for plugin_name, endpoint in _mounted.items():
                if plugin_name in robot.get("name", "").lower():
                    matched_endpoint = endpoint
                    break
            robot["local_endpoint"] = matched_endpoint

        return {"robots": robots, "count": len(robots)}
