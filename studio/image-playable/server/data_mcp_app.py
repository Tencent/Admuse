"""通用数据 MCP 的 HTTP（streamable-http）入口。

用途：让**其它主机上的 Agent**（目标环境测试机等）也能通过标准 MCP 协议
访问集中数据仓库或本地镜像，无需自己实现文件读取与指针解析。

    DR_DATA_SOURCE_ROOT=/path DR_PLATFORM_ROOT=/path \
    python -m server.data_mcp_app --host 0.0.0.0 --port 18091

客户端在 ``.mcp.json`` 里按标准 MCP 配置接入：

    {"mcpServers": {"dr-data": {
        "type": "http",
        "url": "http://<host>:18091/mcp"
    }}}

鉴权：本服务自身不做鉴权（MCP 客户端不便带自定义头），**必须**部署在内网，
或前置一层反向代理做访问控制。只读、只暴露白名单根。
"""
from __future__ import annotations

import argparse
import logging
import os

from server.data_mcp import build

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s data-mcp %(levelname)s %(message)s")


def main() -> None:
    ap = argparse.ArgumentParser(description="通用数据 MCP（streamable-http）")
    ap.add_argument("--host", default=os.environ.get("DR_DATA_MCP_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("DR_DATA_MCP_PORT", "18091")))
    args = ap.parse_args()
    server = build()
    logging.info("dr-data MCP 启动 host=%s port=%s roots=%s",
                 args.host, args.port,
                 {k: v for k, v in os.environ.items()
                  if k in ("DR_DATA_SOURCE_ROOT", "DR_MIRROR_ROOT", "DR_PLATFORM_ROOT")})
    server.run(transport="streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
