"""Outbound MCP client -- call a peer's MCP server directly over its
Tailscale IP. Verified against the installed `mcp` package (v2.x) via
a real loopback smoke test (server + client, real HTTP round trip)
before writing core/mcp_server.py's matching tool set.
"""
import anyio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def _call(url: str, tool_name: str, kwargs: dict):
    async with streamable_http_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, kwargs)
            if result.structured_content and "result" in result.structured_content:
                return result.structured_content["result"]
            if result.content:
                return result.content[0].text
            return None


def call_tool(tailscale_ip: str, port: int, tool_name: str, **kwargs):
    url = f"http://{tailscale_ip}:{port}/mcp"
    return anyio.run(_call, url, tool_name, kwargs)
