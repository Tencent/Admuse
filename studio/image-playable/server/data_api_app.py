"""共享数据只读接口的独立服务入口。

为什么单独起一个 app 而不是挂在 `server.app` 上：
- 数据接口的消费方是独立服务，不需要登录态、会话、静态页；
  独立进程可以单独重启、单独限流，不会因为主服务重启而断掉数据链路。
- 主服务（`server.app`）仍然以 `/api/data` 前缀挂载同一份 router，
  调试时可以只开一个进程。

启动：
    DATA_API_TOKEN=xxx DATA_API_ROOTS="source=/path;platform=/path" \
    python -m server.data_api_app --host 0.0.0.0 --port 18090
"""
from __future__ import annotations

import argparse
import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from server.routes import data_api

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s data-api %(levelname)s %(message)s")

app = FastAPI(title="Shared Data API (read-only)", version="0.1.0")

# 跨源：数据接口的消费方是其它部署（不同 host/port），默认允许只读访问。
# 只读接口无写操作，放开 CORS 的风险可控；如需收紧用 DATA_API_CORS_ORIGINS 指定白名单。
_origins_raw = (os.environ.get("DATA_API_CORS_ORIGINS") or "*").strip()
_origins = ["*"] if _origins_raw == "*" else [o.strip() for o in _origins_raw.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["ETag", "Content-Length", "Content-Range", "Accept-Ranges"],
    max_age=600,
)

app.include_router(data_api.router, prefix="/api/data")


def main() -> None:
    parser = argparse.ArgumentParser(description="共享数据只读 HTTP 接口")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18090)
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
