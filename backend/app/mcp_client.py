# MCP client: one long-lived connection from an agent to the Twiggy MCP server (mcp_server.py).
#
#   client = TwiggyMCPClient(token)
#   await client.connect()      # opens the Streamable HTTP session once, and remembers the tool list
#   await client.call(...)      # many calls, many turns, the same session; reconnects once if it dropped
#   await client.close()        # only when the agent itself exits
#
# Everything runs on the app's one event loop: no helper thread and no second loop.

import logging

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.config import settings

log = logging.getLogger("twiggy.mcp_client")


class TwiggyMCPClient:
    # Where the server is, which token to send, and the tool list once connected.
    def __init__(self, token: str, url: str | None = None):
        self.url = url or f"{settings().self_url}/mcp"
        self.token = token
        self.client: Client | None = None
        self.tools: list = []  # the MCP tools, filled in by connect()

    # A FastMCP client that sends our bearer token on every request.
    def new_client(self) -> Client:
        transport = StreamableHttpTransport(self.url, headers={"Authorization": f"Bearer {self.token}"})
        return Client(transport)

    # Is the session open right now?
    @property
    def connected(self) -> bool:
        return self.client is not None and self.client.is_connected()

    # Open the connection and leave it open, then discover the server's tools.
    async def connect(self) -> None:
        if self.connected:
            return
        self.client = self.new_client()
        await self.client.__aenter__()
        self.tools = await self.client.list_tools()

    # Close the connection. Called only when the agent exits.
    async def close(self) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            await client.__aexit__(None, None, None)

    # async with TwiggyMCPClient(...) connects...
    async def __aenter__(self) -> "TwiggyMCPClient":
        await self.connect()
        return self

    # ...and closes at the end.
    async def __aexit__(self, *exc) -> None:
        await self.close()

    # Run one tool. Returns (True, result) or (False, error_text). A tool error never raises,
    # so the agent can show the error to the model and let it try something else.
    async def call(self, name: str, args: dict) -> tuple[bool, object]:
        if not self.connected:
            log.warning("MCP session dropped; reconnecting")
            await self.close()
            await self.connect()
        result = await self.client.call_tool(name, args, raise_on_error=False)
        if result.is_error:
            return False, " ".join(getattr(c, "text", "") for c in result.content)
        return True, result.structured_content
