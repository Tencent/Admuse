"""热点上游客户端：可选配置的热点 MCP JSON-RPC 接口。

凭据解析顺序（高 → 低）
-----------------------
1. ``HOTSPOT_UPSTREAM_TOKEN`` 或 ``DEEP_RESEARCH_HOTPAT_TOKEN`` 环境变量
2. ``~/.config/adcreative/hotpat.token``（后台页写入，600 权限，不入库）

``HOTSPOT_UPSTREAM_URL`` / ``DEEP_RESEARCH_HOTMCP_URL`` 可配置上游地址；
未配置上游时，本地 ``hotspot.db`` 查询功能仍可离线使用。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_HOTMCP_URL = ""
#: 单次拉取硬上限（上游限制）
MAX_EVENTS_PER_CALL = 200

ENV_TOKEN = "DEEP_RESEARCH_HOTPAT_TOKEN"
ENV_TOKEN_ALT = "HOTSPOT_UPSTREAM_TOKEN"
ENV_URL = "DEEP_RESEARCH_HOTMCP_URL"
ENV_URL_ALT = "HOTSPOT_UPSTREAM_URL"
#: 后台页可写的用户级令牌文件（600 权限）
USER_TOKEN_FILE = Path.home() / ".config" / "adcreative" / "hotpat.token"
#: 可选额外 env 文件（通过环境变量指定，默认不指向系统固定路径）
PLATFORM_ENV_FILE = Path(os.environ.get("ADCREATIVEBUDDY_HOTSPOT_ENV_FILE") or "") if os.environ.get("ADCREATIVEBUDDY_HOTSPOT_ENV_FILE") else None
PLATFORM_TOKEN_FILE = Path(os.environ.get("ADCREATIVEBUDDY_HOTSPOT_TOKEN_FILE") or "") if os.environ.get("ADCREATIVEBUDDY_HOTSPOT_TOKEN_FILE") else None


class HotMCPError(RuntimeError):
    """上游调用失败；消息里不带 token。"""


# --------------------------------------------------------------------- 凭据解析
def _read_token_file(path: Path) -> str:
    try:
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8", errors="replace").strip().strip("\"'")
    except OSError:
        return ""


def _read_env_file(path: Path) -> str:
    """从 ``KEY=VALUE`` 形式的 secrets 文件里取令牌，容忍引号与行尾空白。"""
    try:
        if not path.is_file():
            return ""
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or not line.startswith(ENV_TOKEN + "="):
                continue
            return line.split("=", 1)[1].strip().strip("\"'").rstrip("\r")
    except OSError:
        return ""
    return ""


def resolve_token() -> tuple[str, str]:
    """返回 ``(token, 来源标签)``；都读不到时返回 ``("", "")``。

    来源标签用于后台页展示「令牌是从哪读到的」，不含令牌本身。
    """
    for env_key in (ENV_TOKEN_ALT, ENV_TOKEN):
        raw = (os.environ.get(env_key) or "").strip()
        if raw:
            return raw, "env"
    candidates: list[tuple[Path | None, str]] = [
        (USER_TOKEN_FILE, "user_file"),
        (PLATFORM_ENV_FILE, "platform_env"),
        (PLATFORM_TOKEN_FILE, "platform_file"),
    ]
    for path, label in candidates:
        if path is None:
            continue
        value = _read_env_file(path) if path.name.endswith(".env") else _read_token_file(path)
        if value:
            return value, label
    return "", ""


def resolve_url() -> str:
    """上游地址：环境变量 → ``hotspot.db`` 里的后台页设置 → 默认值（空表示未配置）。"""
    for env_key in (ENV_URL_ALT, ENV_URL):
        raw = (os.environ.get(env_key) or "").strip()
        if raw:
            return raw.rstrip("/") + "/"
    try:
        import importlib.util
        import sys as _sys

        db = _sys.modules.get("hotspot_db")
        if db is None:
            path = Path(__file__).resolve().parent / "hotspot_db.py"
            spec = importlib.util.spec_from_file_location("hotspot_db", path)
            db = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            _sys.modules["hotspot_db"] = db
            spec.loader.exec_module(db)  # type: ignore[union-attr]
        saved = str(db.get_kv("upstream:url", "") or "").strip()
        if saved:
            return saved.rstrip("/") + "/"
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_HOTMCP_URL


def save_url(url: str) -> str:
    """把后台页填写的上游地址存进 ``hotspot.db``；空串表示恢复默认。"""
    import importlib.util
    import sys as _sys

    db = _sys.modules.get("hotspot_db")
    if db is None:
        path = Path(__file__).resolve().parent / "hotspot_db.py"
        spec = importlib.util.spec_from_file_location("hotspot_db", path)
        db = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        _sys.modules["hotspot_db"] = db
        spec.loader.exec_module(db)  # type: ignore[union-attr]
    text = str(url or "").strip()
    if text:
        db.set_kv("upstream:url", text.rstrip("/") + "/")
        return text.rstrip("/") + "/"
    db.delete_kv("upstream:url")
    return DEFAULT_HOTMCP_URL


def token_status() -> dict[str, Any]:
    """对外展示用：只回是否已配置与来源，**绝不回显令牌明文**。"""
    token, source = resolve_token()
    return {
        "token_set": bool(token),
        "token_source": source,
        "url": resolve_url(),
        "user_token_file": str(USER_TOKEN_FILE),
        "user_token_file_exists": USER_TOKEN_FILE.is_file(),
        "platform_env_file": str(PLATFORM_ENV_FILE) if PLATFORM_ENV_FILE else "",
        "platform_env_file_exists": bool(PLATFORM_ENV_FILE and PLATFORM_ENV_FILE.is_file()),
    }


def save_token(token: str, path: Path | None = None) -> dict[str, Any]:
    """把令牌写入 600 权限的文件（默认用户级），供命令行与沙箱复用。

    传空串表示删除该文件。写入后清掉进程内的环境变量缓存，
    让同进程后续调用立刻生效，不必重启服务。
    """
    target = Path(path or USER_TOKEN_FILE)
    text = str(token or "").strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not text:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        os.environ.pop(ENV_TOKEN, None)
        return token_status()
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, target)
    os.environ[ENV_TOKEN] = text
    return token_status()


class HotMCPClient:
    """无状态 JSON-RPC 客户端；SSE 与裸 JSON 两种响应都兼容。"""

    def __init__(self, url: str | None = None, token: str | None = None,
                 timeout_s: int = 60) -> None:
        self.url = (url or resolve_url()).rstrip("/") + "/"
        # 显式传入优先；否则走完整解析链（env → 用户文件 → 平台 secrets），
        # 这样命令行/沙箱/定时任务都不会因为「只有服务进程有环境变量」而 401。
        self.token = token if token is not None else resolve_token()[0]
        self.timeout_s = int(timeout_s)
        # 直连本地或内网服务端时禁用环境代理，避免代理不可达导致断连
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


    # ── 协议 ──
    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """调用 MCP 工具，返回解析后的业务数据。

        取值优先级：``structuredContent.result``（干净结构）→ ``content`` 文本块
        （逐个解析合并）。两种封装在不同工具上都有出现，都要支持。
        """
        payload = {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **({"Authorization": f"Bearer {self.token}"} if self.token else {}),
            },
            method="POST",
        )
        try:
            with self._opener.open(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            raise HotMCPError(f"上游 HTTP {exc.code}：{detail or exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise HotMCPError(f"上游不可达：{exc}") from exc
        return self._decode(raw)

    def _decode(self, raw: str) -> Any:
        text = raw.strip()
        # SSE：多行 data: 拼成一条 JSON-RPC 响应
        if text.startswith("event:") or "\ndata:" in text or text.startswith("data:"):
            chunks: list[str] = []
            for line in text.splitlines():
                if line.startswith("data:"):
                    chunks.append(line[5:].strip())
            text = "\n".join(chunks) or text
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            # 逐行找第一个能解析的 JSON 对象
            msg = None
            for line in text.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
            if msg is None:
                raise HotMCPError(f"上游响应不可解析：{text[:200]}")
        if isinstance(msg, dict) and msg.get("error"):
            err = msg["error"]
            raise HotMCPError(f"上游返回错误：{err.get('message') or err}")
        result = (msg or {}).get("result") if isinstance(msg, dict) else None
        if not isinstance(result, dict):
            return result
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and "result" in structured:
            return structured["result"]
        blocks = result.get("content") or []
        parsed: list[Any] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            text_block = block.get("text")
            if not isinstance(text_block, str):
                continue
            try:
                parsed.append(json.loads(text_block))
            except json.JSONDecodeError:
                parsed.append(text_block)
        if len(parsed) == 1:
            return parsed[0]
        return parsed if parsed else result

    # ── 业务 ──
    def credit_usage(self) -> dict[str, Any]:
        """查看配额消耗（只读，不扣费）。开工前先看，避免撞上限。"""
        out = self.call_tool("get_credit_usage", {})
        return out if isinstance(out, dict) else {"raw": out}

    def hot_events(self, *, days: int = 1, total: int = 200,
                   keywords: str | None = None,
                   event_status: str = "1") -> list[dict[str, Any]]:
        """拉取事件（按 heat 降序，单次最多 200 条）。

        ``keywords`` 非空时上游按短语检索并放宽时段（``event_status=1,3``）。
        """
        total = max(1, min(int(total), MAX_EVENTS_PER_CALL))
        end = dt.datetime.now()
        start = end - dt.timedelta(days=max(1, int(days)))
        args: dict[str, Any] = {
            "start_time": start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_time": end.strftime("%Y-%m-%d %H:%M:%S"),
            "event_status": "1,3" if keywords else event_status,
            "total": total,
            "format_output": False,
            "fields": ("event_id,event,heat,event_level,event_time,keywords,summary,"
                       "om_cate_id,cate_name,source,url,political_figure_involved"),
        }
        if keywords:
            args["keywords"] = keywords
        out = self.call_tool("get_hot_events", args)
        if isinstance(out, dict):
            out = out.get("events") or out.get("data") or []
        if not isinstance(out, list):
            raise HotMCPError(f"get_hot_events 返回非列表：{type(out).__name__}")
        return [e for e in out if isinstance(e, dict)]


def from_env() -> HotMCPClient:
    """按环境、用户令牌文件或平台 secrets 构造客户端。

    凭据解析已收进 ``resolve_token()``，这里只是保留旧调用名（
    ``hotspot_insight`` 等模块按这个签名加载），行为与 ``HotMCPClient()`` 一致。
    """
    return HotMCPClient()
