from mcp.server.fastmcp import FastMCP

mcp = FastMCP("ping-server")


@mcp.tool()
def ping() -> str:
    """返回一个简单的 pong 响应，用于连通性测试。"""
    return "pong"


if __name__ == "__main__":
    mcp.run()
