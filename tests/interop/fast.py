"""Small real v1 FastMCP server for the interop matrix."""
from mcp.server.fastmcp import FastMCP

server = FastMCP("interop")


@server.tool()
def echo(message: str) -> str:
    """Echo a string."""
    return message


if __name__ == "__main__":
    server.run(transport="stdio")
