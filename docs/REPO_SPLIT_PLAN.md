# Repo Split Plan — Orchestrator & Identity

## Executive summary

Split `yakrover-8004-mcp` into two repos with a one-way dependency (`gateway → identity`):

- **`yakrobot-gateway`** (this repo, renamed) — the **robot orchestrator**. Serves
  `/{robot}/mcp` control + the `/fleet/mcp` orchestrator (auction tools, lifecycle),
  plus a new **local** `list_connected_robots` tool that reports robots plugged into the
  gateway. **Zero blockchain code** — `agent0-sdk`/`web3` removed.
  *(Named `yakrobot-gateway`, not `-mcp-gateway`: MCP is the transport for robots today,
  but the gateway is intended to host future robots driven by CLI or skills rather than
  MCP, so the name stays transport-agnostic.)*
- **`yakrobot-identity`** (new) — the **on-chain identity & trust layer**: ERC-8004
  register/update/fix, on-chain discovery, **EAS attestation (create + verify)**, wallet,
  chain config. Every replaceable dependency sits behind a **port** — `agent0-sdk` is one
  swappable `IdentityProvider` adapter, **Pinata/IPFS** a swappable `Storage` adapter.
  Only adapter files import a concrete SDK, so either can be replaced with another SDK or
  our own contracts without touching the rest.

**Scope note:** this plan covers **only** these two repos. It introduces no dependency on
any other repo and requires no changes elsewhere.

**Target location:** both new repos are created under
`/home/anurajenp/source/protocol-institute/pi-drg/`:
- `/home/anurajenp/source/protocol-institute/pi-drg/yakrobot-gateway`
- `/home/anurajenp/source/protocol-institute/pi-drg/yakrobot-identity`

The new repos start with a **fresh git history** (`git init`). The original
`YakRoboticsGarage/yakrover-8004-mcp` stays alive as the canonical historical record — its
full history (and `git blame` for the pre-split chain code) lives there, so we don't
duplicate it into a new org. Each new repo's README carries a provenance line pointing back
to the source repo + the commit SHA it was extracted from.

**Key properties**
- One-way dependency: gateway → identity. Identity imports nothing back.
- No code outside an adapter imports `agent0_sdk` or the Pinata client.
- Registration is **descriptor-driven** (plain `AgentDescriptor`), never plugin-driven.
- The risky refactor is small: one inversion (registration no longer takes a
  `RobotPlugin`) plus moving leaky raw-SDK calls behind the port.

---

## Architecture (target)

```
                         ┌──────────────────────────────────────────────┐
                         │              yakrobot-identity                │
                         │        (on-chain identity & trust)            │
                         │                                               │
   register / discover   │   ┌───────────────────────────────────────┐  │
   / attest / verify     │   │   high-level API (SDK-agnostic)        │  │
        ┌───────────────►│   │   discovery.py  registration.py        │  │
        │                │   │   attestation.py  wallet.py            │  │
        │                │   └───────────────┬───────────────────────┘  │
        │                │         depends only on ports + models        │
        │                │   ┌───────────────┴───────────────────────┐  │
        │                │   │  ports.py : IdentityProvider, Storage  │  │
        │                │   └───────────────┬───────────────────────┘  │
        │                │        ┌──────────┴───────────┐               │
        │                │   ┌────▼─────┐  ┌────▼──────┐  ┌────▼──────┐   │
        │                │   │ agent0   │  │ web3_raw  │  │ pinata    │   │
        │                │   │ adapter  │  │ adapter   │  │ adapter   │   │
        │                │   │ (today)  │  │ (future)  │  │ (today)   │   │
        │                │   └────┬─────┘  └────┬──────┘  └────┬──────┘   │
        │                └────────┼─────────────┼─────────────┼──────────┘
        │                         │ agent0-sdk  │ web3+ABIs   │ IPFS/Pinata
        │                         ▼             ▼             ▼
        │                   ┌─────────────────────────────────────────┐
        │                   │ ERC-8004 registry · EAS · subgraph · IPFS │
        │                   └─────────────────────────────────────────┘
        │   (one-way dependency; identity never imports the gateway)
        │
┌───────┴─────────────────────┐
│   yakrobot-gateway           │
│   (robot orchestrator)       │
│   /{robot}/mcp   control     │
│   /fleet/mcp     orchestrate │
│     • auction tools          │
│     • list_connected_robots  │
│       (LOCAL, no chain)      │
│   robots/* plugins           │
│     (MCP today; CLI/skills   │
│      robots later)           │
│   NO agent0-sdk / web3       │
└──────────────────────────────┘

flow:  serve (gateway) → register / attest (identity) → discover (identity, writes .mcp.json) → connect
```

---

## 1. Two repos, two roles

| Repo | Role | Owns |
|------|------|------|
| **`yakrobot-gateway`** | Robot **orchestrator** | `/{robot}/mcp` control, `/fleet/mcp` orchestration (auction, lifecycle), **local** discovery of plugged-in robots, robot plugins. No chain code. |
| **`yakrobot-identity`** | On-chain **identity & trust** | ERC-8004 register/update/fix, on-chain discovery, EAS attestation (create + verify), wallet, chain/contract config. All on-chain SDK + IPFS behind ports. |

Dependency arrow (one-way): `gateway → identity`.

---

## 2. `yakrobot-identity` — ports & adapters

The whole point: **isolate every replaceable on-chain / storage dependency behind a
narrow interface.** Only adapter files import a concrete SDK.

```
yakrobot-identity/
├── src/identity/
│   ├── ports.py            # IdentityProvider + Storage Protocols (NO concrete SDK)
│   ├── models.py           # SDK-agnostic: AgentDescriptor, AgentSummary,
│   │                       #   RobotRecord, AttestationRequest, Attestation
│   ├── chains.py           # one config per chain: chain_id, rpc, subgraph,
│   │                       #   identity-registry addr, EAS addr+schema+explorer
│   ├── discovery.py        # discover_robots() + discover_robot_agents MCP tool
│   ├── registration.py     # register / update / fix  (descriptor in, AgentRef out)
│   ├── attestation.py      # create_attestation() + get_attestations() (read/verify)
│   ├── wallet.py
│   ├── provider.py         # factory: get_provider()/get_storage() via env/config
│   ├── mcp.py              # optional: register_identity_tools(mcp)
│   └── adapters/
│       ├── agent0.py       # Agent0Adapter  — ONLY file importing agent0_sdk
│       ├── web3_raw.py     # (future) raw web3 + our own ABIs
│       └── pinata.py       # PinataStorage  — ONLY file importing the Pinata client
├── scripts/
│   ├── discover.py         # on-chain discovery CLI + .mcp.json writer (setup flow)
│   ├── register.py         # register a robot (descriptor/flags)
│   ├── update_agent.py
│   ├── fix_metadata.py
│   ├── attest.py           # NEW: create/verify EAS attestations
│   └── generate_wallet.py
deps: web3, eth-abi, eth-account, requests/httpx
extras: agent0   = ["agent0-sdk"]        # the default on-chain adapter
        pinata   = ["<pinata client>"]   # the default storage adapter
        mcp      = ["fastmcp"]           # only if shipping the MCP tool registrar
```

### 2a. The two ports

```python
# ports.py — no concrete SDK imported here
class IdentityProvider(Protocol):
    # registry / identity
    def register_agent(self, d: AgentDescriptor, *, card_uri: str) -> AgentRef: ...
    def update_agent(self, agent_id: str, d: AgentDescriptor, *, card_uri: str) -> AgentRef: ...
    def search_agents(self, *, has_metadata_key=None, fleet_provider=None) -> list[AgentSummary]: ...
    def get_metadata(self, agent_id: int, key: str) -> bytes: ...
    def set_metadata(self, agent_id: int, key: str, value: bytes) -> str: ...
    def get_token_uri(self, agent_id: int) -> str: ...
    # attestation / trust
    def create_attestation(self, a: AttestationRequest) -> AttestationRef: ...
    def get_attestations(self, agent_id: int, chain_id: int) -> list[Attestation]: ...

class Storage(Protocol):                      # IPFS / Pinata seam
    def put_json(self, doc: dict) -> str: ...  # returns ipfs:// URI
    def get_json(self, uri: str) -> dict: ...
```

- **Why card publishing is a separate `Storage` port:** today the agent0-sdk does the
  Pinata upload internally (`ipfs="pinata"`). To make Pinata swappable, the high-level
  `register_robot()` builds the agent card, calls `Storage.put_json()` to get a
  `card_uri`, then passes that URI to `IdentityProvider.register_agent(..., card_uri=)`.
  The provider no longer owns IPFS; the `agent0` adapter is configured to **not** do its
  own upload. Swap Pinata → web3.storage / Filebase / our own gateway by writing one
  `Storage` adapter.

### 2b. High-level API depends only on ports + models
`discover_robots()`, `register_robot()`, `create_attestation()` are written against the
two Protocols and the dataclasses — never against agent0 or Pinata types. Swapping a
backend = a new adapter + a config flag (`IDENTITY_PROVIDER=agent0|web3`,
`IDENTITY_STORAGE=pinata|web3storage`). `provider.py` is the only factory.

### 2c. The four concerns

1. **Registration** — `register_robot(descriptor: AgentDescriptor, *, chain=None)`,
   plain values (name, robot_type, fleet_provider, fleet_domain, image, mcp_endpoint,
   tool_names, bidding_terms dict). The 8004 vocabulary translation
   (`sensor_reading→env_sensing`, currency expansion) lives here. `tool_names` may be
   passed explicitly **or** discovered by hitting the live MCP endpoint.

2. **Discovery** — keep the **hybrid read path as the port contract**:
   `search_agents()` (subgraph-backed list) → per-agent `get_metadata()` (authoritative
   on-chain, bypasses subgraph lag) → `get_token_uri()` + `Storage.get_json()` (IPFS
   card for tools/fleet endpoint/bidding terms). Whether the list comes from agent0's
   indexer, curated subgraph URLs (fed as `subgraphOverrides`), or raw event scans is an
   **adapter detail**. Enrich results with attestation status (from #3).

3. **EAS attestation** — `attestation.py`, built with raw `web3` + `eth_abi` (no agent0
   dependency, so it lives naturally in the `web3_raw` adapter path):
   - `create_attestation(...)` — build → sign → send the EAS `attest` tx, return the UID
     + explorer link.
   - `get_attestations(agent_id, chain_id)` — query the easscan GraphQL endpoint for
     read/verify (the missing half that makes "trust" real).
   - Schema: `(uint256 agentId, uint256 chainId, string fleetType, string fleetName,
     string attestorRole, string notes)`. EAS predeploy address + schema UID + explorer
     live in `chains.py` per chain.

4. **Wallet + chain config** — `wallet.py` plus a single `chains.py` carrying, per chain:
   chain_id, RPC, subgraph URL, identity-registry address, and EAS params.

---

## 3. The seams and how each resolves

### Seam 1 — `registration.py` depends on `RobotPlugin` (backwards dep)
Refactor register/update/fix to take an `AgentDescriptor` (plain values), not a plugin.
Identity then has **zero** `RobotPlugin` import. The gateway's own `scripts/register.py`
maps its `RobotMetadata` → `AgentDescriptor` and calls the identity API.

### Seam 2 — gateway mounts the on-chain discovery tool
Replace `core.discovery.register_discovery_tools` in `create_fleet_server()` with a new
`core/local_discovery.py`:

```python
def register_local_discovery_tools(mcp, plugins, mounted_robots):
    @mcp.tool
    async def list_connected_robots() -> dict:
        """List robots currently plugged into this orchestrator (no chain)."""
        return {"robots": [
            {"name": n, "robot_type": p.metadata().robot_type,
             "local_endpoint": mounted_robots[n], "tools": p.tool_names(),
             "bidding_terms": _terms_dict(p)}
            for n, p in plugins.items()
        ], "count": len(plugins)}
```
`/fleet/mcp` answers "what's plugged in here?" with no `agent0-sdk` / `web3`.

### Seam 3 — shared metadata contract
Gateway owns `plugin.py` (`RobotMetadata`/`BiddingTerms`). Identity's `AgentDescriptor`
mirrors the same fields. Document the field list in the identity README; promote to a
tiny shared package only if drift appears.

---

## 4. Step-by-step plan

### Phase 0 — Prep (this repo)
1. Land/stash current working-tree changes for a clean start.
2. Reconcile the dangling `discover_robot_by_id` import in `scripts/discover.py` (no
   such function exists today — add it or drop the `--agent-id` path).

### Phase 1 — Decouple in place (still one repo, fully testable)
3. Refactor `registration.py` to `AgentDescriptor` signatures (Seam 1); update
   `register.py`/`update_agent.py`/`fix_metadata.py`.
4. Add `core/local_discovery.py`; switch `create_fleet_server`; remove `core.discovery`
   import from `server.py` (Seam 2).
5. Verify gateway no longer imports `core.discovery`/`registration`/`chains`/`wallet`;
   verify identity-bound modules don't import `robots`/`RobotPlugin`/`server`/`auction`.

### Phase 2 — Stand up `yakrobot-identity` with ports
6. Create `/home/anurajenp/source/protocol-institute/pi-drg/yakrobot-identity` as a
   **fresh repo** and copy in the identity files (chains, discovery, registration, wallet
   + on-chain scripts):
   ```bash
   SRC=/home/anurajenp/source/yakroboticsgarage/yakrover-8004-mcp
   SHA=$(git -C "$SRC" rev-parse --short HEAD)
   DEST=/home/anurajenp/source/protocol-institute/pi-drg/yakrobot-identity
   mkdir -p "$DEST"/src/identity "$DEST"/scripts
   cp "$SRC"/src/core/{chains,discovery,registration,wallet}.py "$DEST"/src/identity/
   cp "$SRC"/scripts/{discover,register,update_agent,fix_metadata,generate_wallet}.py "$DEST"/scripts/
   cd "$DEST" && git init
   # add README provenance line: "Extracted from YakRoboticsGarage/yakrover-8004-mcp@$SHA"
   git add -A && git commit -m "Initial commit: extracted from yakrover-8004-mcp@$SHA"
   ```
7. Introduce `ports.py` + `models.py`; move all raw `agent0_sdk` calls into
   `adapters/agent0.py` and the Pinata upload into `adapters/pinata.py`. Rewrite
   `discovery.py`/`registration.py` against the ports.
8. Add `attestation.py` (raw web3 EAS: create + `get_attestations` read/verify) and
   `scripts/attest.py`; fold EAS params into `chains.py`.
9. `pyproject.toml` with `agent0` and `pinata` (and `mcp`) as **extras**, so the core is
   SDK-agnostic. Move first-time setup flow + on-chain sections of `CLAUDE.md` here.
10. Smoke test against testnet: discover, register, attest (create + verify), wallet —
    each via the default adapters.

### Phase 3 — Slim the gateway → `yakrobot-gateway`
11. Create `/home/anurajenp/source/protocol-institute/pi-drg/yakrobot-gateway` as a
    **fresh repo**: copy the current checkout *minus* the files moved to identity (the
    chain modules + on-chain scripts), `git init`, add a README provenance line, and make
    an initial commit referencing the source SHA. Strip `agent0-sdk`/`web3` from
    `pyproject.toml`.
12. Add `yakrobot-identity` as a dependency for the gateway's `scripts/register.py`.
13. Rename project/repo/README; update `serve.py` banner + `CLAUDE.md` (remove on-chain
    commands → point to identity; document `list_connected_robots`).
14. Smoke test: `serve.py --robots fakerover`, `/`, `/fleet/mcp`, `/fakerover/mcp`.

### Phase 4 — Cross-repo wiring
15. Document the end-to-end flow in both READMEs.
16. Per-repo CI. Leave `YakRoboticsGarage/yakrover-8004-mcp` in place as the **historical
    record** (pre-split blame lives there); add a note to its README pointing to the two
    successor repos. No redirect/archive — it stays as the source of provenance.

---

## 5. Validation checklist

**Gateway**
- [ ] `grep -rn "agent0_sdk\|web3\|core.discovery\|core.registration" src scripts` → none
- [ ] `serve.py --robots fakerover` boots; `/fleet/mcp` exposes `list_connected_robots`
      (not `discover_robot_agents`); auction path still works

**Identity**
- [ ] `grep -rn "agent0_sdk" src/identity | grep -v adapters/agent0.py` → none
- [ ] `grep -rn "pinata\|Pinata" src/identity | grep -v adapters/pinata.py` → none
- [ ] `grep -rn "from robots\|RobotPlugin\|server\|auction" src scripts` → none
- [ ] discover lists agents + writes `.mcp.json`; register/update/fix on testnet
- [ ] `attest create` writes; `attest verify` reads back
- [ ] swapping `IDENTITY_PROVIDER`/`IDENTITY_STORAGE` only touches adapter selection

---

## 6. Open decisions

- **A. Descriptor format:** per-robot JSON/TOML descriptor vs. CLI flags vs. a manifest.
- **B. Git history:** ~~`git filter-repo` to preserve vs. fresh start.~~ **Decided: fresh
  start.** The original `yakrover-8004-mcp` survives in YakRoboticsGarage with full history,
  so it's the canonical archive — duplicating that history into the new org via
  `filter-repo` adds no value and produces messy post-split blame. New repos `git init`
  with a README provenance line + initial commit referencing the source SHA.
- **C. Identity ships an MCP registrar** (`register_identity_tools`) so the discovery /
  attestation tools are mountable over MCP, or CLI/library only? (lean: yes → `fastmcp`
  extra.)
- **D. Default chain:** reconcile this repo's `eth-sepolia` default with EAS being
  Base-centric. (lean: per-command default; Base for attest.)
- **E. Second on-chain adapter (`web3_raw`) now or later?** (lean: later — ship the port
  + agent0 adapter first; the raw-web3 EAS code is already a head start.)

## 7. Why this is low-risk
- Only **3 gateway seams**; one real refactor (registration → descriptor).
- `auction/*` + `marketplace_tools.py` import only `core.plugin` — unaffected by the
  chain-code move.
- EAS attestation is raw web3 (no agent0) — it proves the `web3_raw` adapter path.
- All decoupling (Phase 1) happens in this repo first and is testable before any files
  move.
