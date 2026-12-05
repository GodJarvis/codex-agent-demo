from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mcp import types
from mcp.server import MCPServer

server = MCPServer("agent-tools")


@server.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def current_time(timezone: str = "Asia/Shanghai") -> str:
    """查询指定 IANA 时区的当前日期和时间，例如 Asia/Shanghai 或 UTC。"""
    try:
        zone = ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("请输入有效的 IANA 时区名称") from None
    return datetime.now(zone).isoformat(timespec="seconds")


if __name__ == "__main__":
    server.run()
