import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastmcp import FastMCP

from core.plugin import RobotPlugin

load_dotenv()

logger = logging.getLogger(__name__)


def _make_auth():
    """Create shared auth provider if MCP_BEARER_TOKEN is set."""
    bearer_token = os.getenv("MCP_BEARER_TOKEN")
    if not bearer_token:
        return None
    from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

    return StaticTokenVerifier(
        tokens={bearer_token: {"client_id": "mcp-client", "scopes": []}}
    )


def create_robot_server(plugin: RobotPlugin) -> FastMCP:
    """Create an isolated FastMCP server for a single robot plugin."""
    meta = plugin.metadata()
    auth = _make_auth()

    mcp = FastMCP(
        name=meta.name,
        instructions=f"Control and monitor: {meta.name}",
        auth=auth,
    )
    plugin.register_tools(mcp)

    from core.marketplace_tools import register as register_marketplace_tools
    register_marketplace_tools(mcp, plugin)

    return mcp


def create_fleet_server(
    plugins: dict[str, RobotPlugin],
    mounted_robots: dict[str, str] | None = None,
    auction_engine=None,
) -> FastMCP:
    """Create the fleet orchestrator MCP server (local discovery + lifecycle).

    Args:
        plugins: Map of plugin name → instantiated plugin, for local discovery.
        mounted_robots: Map of plugin name → endpoint path, so discovery results
                        include each robot's local URL.
    """
    auth = _make_auth()

    mcp = FastMCP(
        name="Robot Fleet Orchestrator",
        instructions="List robots connected to this gateway and manage the fleet.",
        auth=auth,
    )

    from core.local_discovery import register_local_discovery_tools

    register_local_discovery_tools(mcp, plugins, mounted_robots=mounted_robots)

    if auction_engine is not None:
        try:
            from auction.mcp_tools import register_auction_tools

            register_auction_tools(mcp, auction_engine)
        except ImportError:
            pass  # auction package not installed, skip

    return mcp


def create_gateway(plugins: dict[str, RobotPlugin]) -> FastAPI:
    """Create a FastAPI gateway that sub-mounts each robot's MCP server.

    Each robot gets its own isolated FastMCP instance mounted at /{name}/.
    The fleet orchestrator is mounted at /fleet/.
    All served on a single port behind one ngrok tunnel.

    FastMCP v3 requires each MCP app's lifespan to be started for its
    StreamableHTTPSessionManager task group. We compose all lifespans
    into the gateway's lifespan.
    """
    mcp_apps = {}
    mounted_robots: dict[str, str] = {}
    for name, plugin in plugins.items():
        mcp = create_robot_server(plugin)
        mcp_apps[name] = mcp.http_app()
        mounted_robots[name] = f"/{name}/mcp"

    # Stripe payment handler (optional — requires marketplace extra + env vars)
    payment_handler = None
    stripe_key = os.getenv("STRIPE_SECRET_KEY")
    stripe_webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if stripe_key and stripe_webhook_secret:
        base_url = os.getenv("NGROK_DOMAIN", "")
        if base_url and not base_url.startswith("http"):
            base_url = f"https://{base_url}"
        if not base_url:
            logger.warning(
                "STRIPE_SECRET_KEY/STRIPE_WEBHOOK_SECRET are set but NGROK_DOMAIN is empty. "
                "Stripe requires absolute success/cancel URLs — set NGROK_DOMAIN to enable "
                "Stripe payments."
            )
        else:
            try:
                from auction.payments import StripePaymentHandler
                connect_account_id = os.getenv("STRIPE_CONNECT_ACCOUNT_ID") or None
                payment_handler = StripePaymentHandler(
                    stripe_key,
                    stripe_webhook_secret,
                    base_url,
                    connect_account_id=connect_account_id,
                )
            except ImportError:
                logger.warning(
                    "STRIPE_SECRET_KEY/STRIPE_WEBHOOK_SECRET are set but the 'stripe' package "
                    "is not installed. Run 'uv sync --extra marketplace' to enable Stripe payments."
                )

    # Fleet orchestrator (discovery + auction tools)
    from auction.engine import AuctionEngine
    auction_engine = AuctionEngine(plugins, payment_handler=payment_handler)
    fleet_mcp = create_fleet_server(plugins, mounted_robots=mounted_robots, auction_engine=auction_engine)
    mcp_apps["fleet"] = fleet_mcp.http_app()

    @asynccontextmanager
    async def lifespan(app):
        # Start all MCP app lifespans (initializes their task groups)
        async with _compose_lifespans(mcp_apps.values()):
            yield

    app = FastAPI(title="Robot Fleet Gateway", lifespan=lifespan)

    for name, mcp_app in mcp_apps.items():
        app.mount(f"/{name}", mcp_app)

    @app.get("/")
    async def index():
        return {
            "service": "Robot Fleet Gateway",
            "robots": {
                name: {
                    "mcp_endpoint": f"/{name}/mcp",
                    "tools": plugin.tool_names(),
                }
                for name, plugin in plugins.items()
            },
            "fleet_endpoint": "/fleet/mcp",
            "stripe_webhook": "/stripe/webhook" if payment_handler else None,
        }

    if payment_handler is not None:
        from auction.webhooks import make_stripe_webhook_route
        app.add_api_route(
            "/stripe/webhook",
            make_stripe_webhook_route(payment_handler, auction_engine),
            methods=["POST"],
        )

    return app


@asynccontextmanager
async def _compose_lifespans(apps):
    """Recursively enter the lifespan of each ASGI app."""
    apps = list(apps)
    if not apps:
        yield
        return

    first, *rest = apps
    async with first.lifespan(first):
        async with _compose_lifespans(rest):
            yield
