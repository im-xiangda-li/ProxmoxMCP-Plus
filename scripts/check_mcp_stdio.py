"""Exercise the installed console script without a live Proxmox endpoint."""

import sysconfig
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check_stdio() -> None:
    sdk_version = version("mcp")
    assert sdk_version == "1.30.0", sdk_version
    command = Path(sysconfig.get_path("scripts")) / "proxmox-mcp-plus"
    with TemporaryDirectory() as temp_dir:
        params = StdioServerParameters(
            command=str(command),
            cwd=temp_dir,
            env={
                "PROXMOX_HOST": "127.0.0.1",
                "PROXMOX_USER": "mcp-test@pve",
                "PROXMOX_TOKEN_NAME": "synthetic",
                "PROXMOX_TOKEN_VALUE": "synthetic",
                "PROXMOX_JOBS_SQLITE_PATH": str(Path(temp_dir) / "jobs.sqlite3"),
                "MCP_TRANSPORT": "STDIO",
                "MCP_TOOL_ALLOWLIST": "get_nodes",
                "LOG_LEVEL": "WARNING",
            },
        )
        with anyio.fail_after(20):
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    initialized = await session.initialize()
                    result = await session.list_tools()

    assert initialized.serverInfo.name == "ProxmoxMCP"
    assert [tool.name for tool in result.tools] == ["get_nodes"]
    annotations = result.tools[0].annotations
    assert annotations is not None and annotations.readOnlyHint is True
    print(f"Verified proxmox-mcp-plus stdio initialize and tools/list with MCP SDK {sdk_version}")


if __name__ == "__main__":
    anyio.run(check_stdio)
