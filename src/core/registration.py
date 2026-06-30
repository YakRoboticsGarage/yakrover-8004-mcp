"""Generic ERC-8004 on-chain registration and update.

Operates on a plain ``AgentDescriptor`` — it has no knowledge of robot plugins or
gateway deployment details (public endpoints arrive pre-resolved on the descriptor).
This is the on-chain layer that moves to ``yakrobot-identity``.
"""

import os

from agent0_sdk import SDK
from agent0_sdk.core.models import EndpointType
from dotenv import load_dotenv

from core.chains import get_chain
from core.descriptor import AgentDescriptor

load_dotenv()


def _make_sdk(*, ipfs: bool = False, chain: str | None = None) -> SDK:
    """Create an Agent0 SDK instance.

    Args:
        ipfs: Whether to configure IPFS/Pinata for metadata uploads.
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the
               ``CHAIN`` env var or ``eth-sepolia``. ``RPC_URL`` in ``.env``
               overrides the chain's default RPC; if unset, the chain's
               bundled public RPC is used automatically.
    """
    chain_cfg = get_chain(chain)
    # RPC_URL only overrides the RPC when no explicit chain was requested.
    # When --chain is specified, use that chain's own default RPC so the
    # transaction lands on the correct network.
    rpc_url = (os.getenv("RPC_URL") if chain is None else None) or chain_cfg["rpc"]
    kwargs = dict(
        chainId=chain_cfg["chain_id"],
        rpcUrl=rpc_url,
        signer=os.environ["SIGNER_PVT_KEY"],
    )
    if ipfs:
        kwargs["ipfs"] = "pinata"
        kwargs["pinataJwt"] = os.environ["PINATA_JWT"]
    return SDK(**kwargs)


def _build_metadata(d: AgentDescriptor) -> dict:
    """Build the flat metadata dict stored in the IPFS agent card.

    Always includes the four base keys. When the descriptor opts into the
    marketplace (``bidding_terms is not None``), three additional bidding-terms
    keys are appended as flat strings so any client can read them without fetching
    the full structure.

    ``task_categories`` uses the marketplace vocabulary (``env_sensing``,
    ``visual_inspection``) — internal names (``sensor_reading``, ``camera``) are
    translated on write, parsed back on discovery read.
    """
    _category_map = {
        "sensor_reading": "env_sensing",
        "camera": "visual_inspection",
    }
    metadata: dict = {
        "category": "robot",
        "robot_type": d.robot_type,
        "fleet_provider": d.fleet_provider,
        "fleet_domain": d.fleet_domain,
    }
    terms = d.bidding_terms
    if terms is not None:
        # dict.fromkeys preserves order and de-duplicates in case a descriptor
        # mixes internal and marketplace vocabulary in accepted_task_types.
        accepted = terms.get("accepted_task_types", [])
        categories = ",".join(dict.fromkeys(_category_map.get(t, t) for t in accepted))
        # "usd" → "usd,usdc"; "usdc" → "usdc" (already the preferred currency)
        currency = terms.get("currency", "usd")
        accepted_currencies = currency if currency == "usdc" else f"{currency},usdc"
        metadata.update({
            "min_bid_price": str(terms["min_price_cents"]),
            "accepted_currencies": accepted_currencies,
            "task_categories": categories,
        })
    return metadata


def register_robot(descriptor: AgentDescriptor, chain: str | None = None) -> None:
    """Register an agent on ERC-8004.

    Reads SIGNER_PVT_KEY and PINATA_JWT from the environment. RPC_URL is optional —
    if unset, the selected chain's default public RPC is used. Uploads metadata to
    IPFS via Pinata, then submits the registration transaction and waits for it to
    be mined.

    Args:
        descriptor: The agent descriptor (name, classification, endpoints, tools,
                    bidding terms). Public endpoints must already be resolved.
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the ``CHAIN`` env
               var or ``eth-sepolia``.
    """
    sdk = _make_sdk(ipfs=True, chain=chain)

    agent = sdk.createAgent(
        name=descriptor.name,
        description=descriptor.description,
        image=descriptor.image or "",
    )

    # auto_fetch=False: the SDK's EndpointCrawler doesn't support MCP
    # streamable-http transport (sends wrong headers, gets 400).
    # We set the tool list manually instead.
    agent.setMCP(descriptor.mcp_endpoint, auto_fetch=False)

    mcp_ep = next(ep for ep in agent.registration_file.endpoints if ep.type == EndpointType.MCP)
    mcp_ep.meta["mcpTools"] = descriptor.tool_names
    mcp_ep.meta["fleetEndpoint"] = descriptor.fleet_endpoint
    # Embed bidding terms in the IPFS card service dict so they are discoverable.
    # (RegistrationFile.to_dict() omits the top-level metadata field, so
    # agent.setMetadata() alone is not sufficient to persist these values.)
    built = _build_metadata(descriptor)
    for key in ("min_bid_price", "accepted_currencies", "task_categories"):
        if key in built:
            mcp_ep.meta[key] = built[key]

    agent.setTrust(reputation=True)
    agent.setActive(True)
    agent.setX402Support(False)

    agent.setMetadata(built)

    chain_cfg = get_chain(chain)
    print(f"Registering '{descriptor.name}' on {chain_cfg['name']} (chain {chain_cfg['chain_id']})...")
    print(f"  MCP endpoint:   {descriptor.mcp_endpoint}")
    print(f"  Fleet endpoint: {descriptor.fleet_endpoint}")
    print(f"  Tools: {descriptor.tool_names}")
    print(f"  robot_type={descriptor.robot_type}, fleet_provider={descriptor.fleet_provider}, fleet_domain={descriptor.fleet_domain}")
    print()

    print("Submitting registration transaction...")
    tx_handle = agent.registerIPFS()
    print(f"Transaction submitted: {tx_handle.tx_hash}")

    print("Waiting for transaction to be mined...")
    mined = tx_handle.wait_mined(timeout=120)
    reg_file = mined.result

    print(f"\nAgent registered on {chain_cfg['name']}!")
    print(f"Agent ID:  {reg_file.agentId}")
    print(f"Agent URI: {reg_file.agentURI}")


def update_robot(descriptor: AgentDescriptor, agent_id: str, chain: str | None = None) -> None:
    """Update an existing on-chain agent.

    Loads the agent by ID, updates its MCP endpoint, tool list, and metadata from
    the descriptor, re-uploads to IPFS, and submits the update transaction. RPC_URL
    is optional — if unset, the selected chain's default public RPC is used.

    Args:
        descriptor: The agent descriptor with current values (endpoints resolved).
        agent_id: On-chain agent ID (e.g. "11155111:989").
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the ``CHAIN`` env
               var or ``eth-sepolia``.
    """
    sdk = _make_sdk(ipfs=True, chain=chain)

    print(f"Loading agent {agent_id}...")
    agent = sdk.loadAgent(agent_id)
    print(f"  Name: {agent.name}")
    print(f"  Current MCP endpoint: {agent.mcpEndpoint}")
    print(f"  Current tools: {agent.mcpTools}")

    agent.setMCP(descriptor.mcp_endpoint, auto_fetch=False)

    mcp_ep = next(ep for ep in agent.registration_file.endpoints if ep.type == EndpointType.MCP)
    mcp_ep.meta["mcpTools"] = descriptor.tool_names
    mcp_ep.meta["fleetEndpoint"] = descriptor.fleet_endpoint
    built = _build_metadata(descriptor)
    for key in ("min_bid_price", "accepted_currencies", "task_categories"):
        if key in built:
            mcp_ep.meta[key] = built[key]

    agent.setMetadata(built)

    print(f"\n  Updated MCP endpoint:   {descriptor.mcp_endpoint}")
    print(f"  Updated fleet endpoint: {descriptor.fleet_endpoint}")
    print(f"  Updated tools: {descriptor.tool_names}")
    print(f"  robot_type={descriptor.robot_type}, fleet_provider={descriptor.fleet_provider}, fleet_domain={descriptor.fleet_domain}")

    print("\nSubmitting update transaction...")
    tx_handle = agent.registerIPFS()
    print(f"Transaction submitted: {tx_handle.tx_hash}")

    print("Waiting for transaction to be mined...")
    mined = tx_handle.wait_mined(timeout=120)
    reg_file = mined.result

    print(f"\nAgent updated!")
    print(f"Agent ID:  {reg_file.agentId}")
    print(f"Agent URI: {reg_file.agentURI}")


def fix_metadata(descriptor: AgentDescriptor, agent_id_int: int, chain: str | None = None) -> None:
    """Fix on-chain metadata for an existing agent.

    Directly sets metadata keys on-chain (without IPFS re-upload). Useful for
    correcting metadata after registration or migrating from old key names (e.g.
    agent_type → category). RPC_URL is optional — if unset, the selected chain's
    default public RPC is used.

    Args:
        descriptor: The descriptor with the correct metadata values.
        agent_id_int: Numeric agent ID on the identity registry.
        chain: Chain name (e.g. ``"base-mainnet"``). Defaults to the ``CHAIN`` env
               var or ``eth-sepolia``.
    """
    sdk = _make_sdk(chain=chain)

    expected = {
        "category": b"robot",
        "robot_type": descriptor.robot_type.encode(),
        "fleet_provider": descriptor.fleet_provider.encode(),
        "fleet_domain": descriptor.fleet_domain.encode(),
    }

    print(f"Fixing metadata for agent {agent_id_int} ({descriptor.name})...")
    print()

    # Read and fix each key
    for key, want in expected.items():
        current = sdk.identity_registry.functions.getMetadata(agent_id_int, key).call()
        current_str = current.decode() if current else "(empty)"
        want_str = want.decode()

        if current == want:
            print(f"  {key} = {current_str}  (already correct)")
            continue

        print(f"  {key}: {current_str} → {want_str}")
        tx = sdk.web3_client.transact_contract(
            sdk.identity_registry, "setMetadata", agent_id_int, key, want
        )
        sdk.web3_client.wait_for_transaction(tx, timeout=60)
        print(f"    Done (tx: {tx})")

    # Clean up legacy keys
    legacy_keys = ["agent_type"]
    for key in legacy_keys:
        val = sdk.identity_registry.functions.getMetadata(agent_id_int, key).call()
        if val:
            print(f"  Clearing legacy key '{key}' (was: {val.decode()})...")
            tx = sdk.web3_client.transact_contract(
                sdk.identity_registry, "setMetadata", agent_id_int, key, b""
            )
            sdk.web3_client.wait_for_transaction(tx, timeout=60)
            print(f"    Done (tx: {tx})")

    # Verify
    print("\nVerification:")
    for key in expected:
        val = sdk.identity_registry.functions.getMetadata(agent_id_int, key).call()
        print(f"  {key} = {val.decode() if val else '(empty)'}")
