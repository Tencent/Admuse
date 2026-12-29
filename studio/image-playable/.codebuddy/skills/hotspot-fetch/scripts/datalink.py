"""数据链路运行时配置：路径 / API / 令牌的统一解析。

配置来源
--------
仓库根 ``conf/main.conf``（替代已停用的 ``data_link.json``）::

    # 集中数据源根（只读）：包含 00_meta / 01_vlm_understanding / 04_hot_library
    DR_PLATFORM_ROOT=/path/to/your/data_source
    # 可选
    DR_DATA_SOURCE_ROOT=/another/source/root
    DATA_API_URL=http://host:18090
    DATA_API_TOKEN=xxx
    DR_DATA_LINK_MODE=local     # local | api | hybrid

解析优先级（高 → 低）
----------------------
1. 环境变量（部署脚本从 ``conf/main.conf`` 注入后 export）
2. ``conf/main.conf``（独立脚本 / 未走启动脚本时读取）
3. 内置默认值

说明：配置文件里的 ``DR_PLATFORM_ROOT`` 表示**集中数据源根**；运行期的
``DR_PLATFORM_ROOT`` 环境变量仍表示**平台写入根**，两者由启动脚本完成映射。
配置文件只读，不再支持通过前端面板或 ``data_link.json`` 回写。

纪律
----
- **令牌不回显**：接口只返回 ``token_set: true/false``，绝不返回明文。
- **缺失即明确报错**：给出「该配哪一项、当前值是什么、如何修」，不静默回退到
  一个看起来能用其实读不到数据的目录。
"""
from __future__ import annotations

import os
import stat
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CONFIG_NAME = "main.conf"
ENV_CONFIG_FILE = "ADCREATIVEBUDDY_MAIN_CONF"
ENV_MODE = "DR_DATA_LINK_MODE"
ENV_SOURCE = "DR_DATA_SOURCE_ROOT"
ENV_API = "DATA_API_URL"
ENV_TOKEN = "DATA_API_TOKEN"

MODES = ("local", "api", "hybrid")


# --------------------------------------------------------------------- 路径
def _env(*names: str) -> str:
    for name in names:
        raw = (os.environ.get(name) or "").strip()
        if raw:
            return raw
    return ""


def platform_root() -> Path:
    """**写入根**：热点快照、派生缓存、爆款图字节、趋势索引都落在这里。

    解析顺序：
    1. ``ADCREATIVEBUDDY_HOTSPOT_DB_ROOT`` / ``HOTSPOT_DB_ROOT`` / ``DR_HOTSPOT_ROOT`` / ``DR_PLATFORM_ROOT``
    2. ``$ADCREATIVEBUDDY_DATA_ROOT/state``
    3. ``<repo>/var/shared``（仅本机调试兜底）
    """
    raw = _env(
        "ADCREATIVEBUDDY_HOTSPOT_DB_ROOT",
        "HOTSPOT_DB_ROOT",
        "DR_HOTSPOT_ROOT",
        "DR_PLATFORM_ROOT",
    )
    if raw:
        return Path(raw).expanduser().resolve()
    data_root = _env("ADCREATIVEBUDDY_DATA_ROOT")
    if data_root:
        return (Path(data_root).expanduser().resolve() / "state")
    return _repo_root() / "var" / "shared"


def bootstrap_root() -> Path:
    """兼容别名：写入根。配置不再依赖引导目录，保留函数避免调用方报错。"""
    return platform_root()


def config_path(root: Path | None = None) -> Path:
    """配置文件路径：环境变量指定，或仓库根 ``conf/main.conf``。"""
    if root is not None:
        return Path(root) / CONFIG_NAME
    raw = (os.environ.get(ENV_CONFIG_FILE) or "").strip()
    if raw:
        return Path(raw).expanduser()
    return _repo_root() / "conf" / CONFIG_NAME


def read_config(root: Path | None = None) -> dict[str, str]:
    """读取 ``key=value`` 配置；不识别 JSON，也不再回写。"""
    target = config_path(root)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return {}
    payload: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            payload[key] = value
    return payload


def _repo_root() -> Path:
    """仓库根：从本文件位置回溯（scripts → hotspot-fetch → skills → .codebuddy → 仓库）。"""
    return Path(__file__).resolve().parents[4]


# --------------------------------------------------------------------- 解析
def resolve(root: Path | None = None) -> dict[str, Any]:
    """按「环境变量 → conf/main.conf → 默认值」合成最终生效配置。"""
    cfg = read_config(root)
    # 环境变量优先：run_api_server.sh 会把 conf/main.conf 注入为环境变量。
    source = str(os.environ.get(ENV_SOURCE) or cfg.get("DR_DATA_SOURCE_ROOT")
                 or cfg.get("DR_PLATFORM_ROOT") or "").strip()
    api_url = str(os.environ.get(ENV_API) or cfg.get("DATA_API_URL")
                  or "").strip().rstrip("/")
    token = str(os.environ.get(ENV_TOKEN) or cfg.get("DATA_API_TOKEN")
                or "").strip()
    mode = str(os.environ.get(ENV_MODE) or cfg.get("DR_DATA_LINK_MODE")
               or "").strip().lower()
    if not mode:
        # 未显式配置时按可用性推断：有本地根优先 local，其次 api
        if source and Path(source).is_dir():
            mode = "local"
        elif api_url:
            mode = "api"
        else:
            mode = "local"
    if mode not in MODES:
        mode = "hybrid"

    # local 模式下若本地根不可用，自动降级到 api（若配了接口）
    source_ok = bool(source) and Path(source).is_dir()
    if mode in ("local", "hybrid") and not source_ok and api_url:
        effective = "api"
    elif mode == "api" and not api_url and source_ok:
        effective = "local"
    else:
        effective = mode

    return {
        "mode": mode,
        "effective_mode": effective,
        "source_root": source,
        "source_ok": source_ok,
        "api_url": api_url,
        "token_set": bool(token),
        "api_roots": {},
        # 写入根：产物（快照/缓存/爆款图/索引）实际落盘的位置
        "platform_root": str(platform_root()),
        "bootstrap_root": str(bootstrap_root()),
        "config_file": str(config_path(root)),
        "config_exists": config_path(root).is_file(),
        "_token": token,          # 内部使用；对外输出前必须剔除
    }


def public_view(root: Path | None = None) -> dict[str, Any]:
    """对外展示用：剔除令牌明文，只留 ``token_set``。"""
    view = resolve(root)
    view.pop("_token", None)
    view["modes"] = list(MODES)
    view["env"] = {
        "DR_DATA_SOURCE_ROOT": os.environ.get(ENV_SOURCE) or "",
        "DATA_API_URL": os.environ.get(ENV_API) or "",
        "DATA_API_TOKEN_set": bool(os.environ.get(ENV_TOKEN)),
    }
    return view


# --------------------------------------------------------------------- 读取
class DataLinkError(RuntimeError):
    """数据链路不可用；错误信息必须能指导用户怎么修。"""


def source_root(root: Path | None = None) -> Path:
    """集中仓库根。local/hybrid 且目录可用时返回；否则抛 DataLinkError。"""
    cfg = resolve(root)
    raw = cfg.get("source_root") or ""
    if raw:
        path = Path(raw).expanduser()
        if path.is_dir():
            return path.resolve()
    raise DataLinkError(
        "本地数据根不可用：source_root="
        f"{raw or '（未设置）'}。"
        "请修改 conf/main.conf 的 DR_PLATFORM_ROOT（集中数据源根），"
        "或配置 DATA_API_URL 后重启服务。"
    )


def api_base(root: Path | None = None) -> str:
    cfg = resolve(root)
    url = cfg.get("api_url") or ""
    if not url:
        raise DataLinkError(
            "数据接口地址未配置。请在 conf/main.conf 中配置 DATA_API_URL（如 http://host:18090）。"
        )
    return url


def api_token(root: Path | None = None) -> str:
    """接口令牌：配置 → env → 平台 token 文件（600 权限、不入库）。

    令牌可能只存在于部署机上的一个受限文件里（`~/.config/adcreative/data_api.token`），
    环境变量未必注入。这里做最后一层兜底，避免「配置看着对、请求却 401」。
    """
    cfg = resolve(root)
    token = str(cfg.get("_token") or "").strip()
    if token:
        return token
    for candidate in (Path.home() / ".config" / "adcreative" / "data_api.token",):
        try:
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except OSError:
            continue
    return ""


def _request(url: str, token: str, *, timeout: int = 60,
             method: str = "GET") -> bytes:
    headers = {"X-Data-Token": token} if token else {}
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise DataLinkError(f"数据接口返回 {exc.code}：{url}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DataLinkError(f"数据接口不可达：{url}（{type(exc).__name__}）") from exc


def read_bytes(rel: str, *, cache_dir: Path | None = None,
               root: Path | None = None, max_bytes: int = 512 << 20) -> bytes:
    """按模式读取一个文件：本地直读，或经接口拉取（可选本地缓存）。

    ``rel`` 是相对集中仓库根的路径，例如 ``00_meta/2277/snapshots/20261129.csv``。
    """
    cfg = resolve(root)
    error: str = ""
    if cfg["effective_mode"] in ("local", "hybrid"):
        try:
            path = source_root(root) / rel
            if path.is_file():
                return path.read_bytes()
            error = f"本地不存在：{path}"
        except DataLinkError as exc:
            error = str(exc)
    # 走接口
    try:
        stream = open_stream(rel, root=root, timeout=300)
        try:
            chunks: list[bytes] = []
            total = 0
            while True:
                piece = stream.read(4 << 20)
                if not piece:
                    break
                chunks.append(piece.encode("utf-8") if isinstance(piece, str) else piece)
                total += len(chunks[-1])
                if total > max_bytes:
                    raise DataLinkError(
                        f"文件超过 {max_bytes} 字节上限，拒绝整读：{rel}")
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        payload = b"".join(chunks)
        if cache_dir is not None:
            try:
                target = cache_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_bytes(payload)
                os.replace(tmp, target)
            except OSError:
                pass
        return payload
    except DataLinkError as exc:
        raise DataLinkError(
            f"读取 {rel} 失败：{error or '本地不可用'}；接口也不可用（{exc}）。"
            "请检查 conf/main.conf 的 DR_PLATFORM_ROOT / DATA_API_URL。"
        ) from exc


def open_stream(rel: str, *, root: Path | None = None,
                timeout: int = 300, chunk_bytes: int = 8 << 20) -> Any:
    """按模式打开一个**可逐行读取的文本流**，用于 400 MB 级 CSV 这类大文件。

    本地模式直接开文件句柄；接口模式用 HTTP Range 分段拉取后拼接成流
    （数据接口对超过 8 MiB 的文件返回 409，必须走 Range）。
    两者都只占常量内存——单份 meta 快照 408 MB，整读会直接打满容器。
    """
    cfg = resolve(root)
    error = ""
    if cfg["effective_mode"] in ("local", "hybrid"):
        try:
            path = source_root(root) / rel
            if path.is_file():
                return path.open("r", encoding="utf-8", errors="replace", newline="")
            error = f"本地不存在：{path}"
        except DataLinkError as exc:
            error = str(exc)
    try:
        base = api_base(root)
        token = api_token(root)
        url = f"{base}/api/data/get/source/{urllib.parse.quote(rel.lstrip('/'))}"
        return _RangeTextStream(url, token, timeout=timeout, chunk_bytes=chunk_bytes)
    except DataLinkError as exc:
        raise DataLinkError(
            f"打开 {rel} 失败：{error or '本地不可用'}；接口也不可用（{exc}）。"
            "请检查 conf/main.conf 的 DR_PLATFORM_ROOT / DATA_API_URL。"
        ) from exc


class _RangeTextStream:
    """把 HTTP Range 分段响应拼成一个可 ``readline`` 的文本流。

    为什么不用普通 GET：数据接口对 >8 MiB 的文件返回 409，强制调用方分段拉。
    这里按固定块长顺序 Range，边拉边解码，内存只留一块 + 一行。
    """

    def __init__(self, url: str, token: str, *, timeout: int = 300,
                 chunk_bytes: int = 8 << 20) -> None:
        self._url = url
        self._token = token
        self._timeout = timeout
        self._chunk = max(64 << 10, int(chunk_bytes))
        self._offset = 0
        self._buffer = b""
        self._eof = False
        self._decoder = None
        self._pending = ""

    # ── 内部：拉一块 ──
    def _fetch_chunk(self) -> None:
        headers = {"Range": f"bytes={self._offset}-{self._offset + self._chunk - 1}"}
        if self._token:
            headers["X-Data-Token"] = self._token
        req = urllib.request.Request(self._url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                data = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            if exc.code == 416:          # Range 越界 = 已到文件末尾
                self._eof = True
                return
            raise DataLinkError(f"数据接口返回 {exc.code}：{self._url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DataLinkError(
                f"数据接口不可达：{self._url}（{type(exc).__name__}）") from exc
        if not data:
            self._eof = True
            return
        self._offset += len(data)
        if status == 200:                # 服务端忽略了 Range，一次给了全文
            self._eof = True
        elif len(data) < self._chunk:
            self._eof = True
        self._buffer += data

    def _fill(self) -> bool:
        """补足缓冲区；返回是否还能继续。"""
        if self._buffer:
            return True
        if self._eof:
            return False
        self._fetch_chunk()
        return bool(self._buffer)

    def readline(self) -> str:
        while True:
            idx = self._buffer.find(b"\n")
            if idx >= 0:
                line = self._buffer[:idx + 1]
                self._buffer = self._buffer[idx + 1:]
                return line.decode("utf-8", "replace")
            if not self._fill():
                # 末尾没有换行的情况
                if self._buffer:
                    tail, self._buffer = self._buffer, b""
                    return tail.decode("utf-8", "replace")
                return ""
            # 缓冲区里还没有换行，继续拉

    def __iter__(self):
        return self

    def __next__(self) -> str:
        line = self.readline()
        if not line:
            raise StopIteration
        return line

    def read(self, size: int = -1) -> str:
        while size < 0 and self._fill():
            pass
        if size < 0:
            data, self._buffer = self._buffer, b""
            return data.decode("utf-8", "replace")
        while len(self._buffer) < size and self._fill():
            pass
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data.decode("utf-8", "replace")

    def close(self) -> None:
        self._buffer = b""
        self._eof = True

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def exists(rel: str, root: Path | None = None) -> bool:
    """文件是否存在（本地优先，其次接口探测）。"""
    try:
        path = source_root(root) / rel
        if path.exists():
            return True
    except DataLinkError:
        pass
    try:
        base = api_base(root)
        url = f"{base}/api/data/stat/source/{urllib.parse.quote(rel.lstrip('/'))}"
        _api_call(url, api_token(root), timeout=20)
        return True
    except (DataLinkError, json.JSONDecodeError):
        return False


def _api_call(url: str, token: str, *, timeout: int = 60) -> Any:
    """请求数据接口并解析 JSON。"""
    raw = _request(url, token, timeout=timeout)
    return json.loads(raw.decode("utf-8", "replace"))


def list_dir(rel: str, *, root: Path | None = None,
             suffix: str = "", limit: int = 2000) -> list[str]:
    """列出目录条目名（本地优先，其次接口分页拉全）。"""
    cfg = resolve(root)
    if cfg["effective_mode"] in ("local", "hybrid"):
        try:
            path = source_root(root) / rel
            if path.is_dir():
                return [p.name for p in path.iterdir()
                        if p.is_file() and (not suffix or p.name.endswith(suffix))][:limit]
        except DataLinkError:
            pass
    try:
        base = api_base(root)
        token = api_token(root)
        out: list[str] = []
        offset = 0
        while len(out) < limit:
            page = min(500, limit - len(out))
            url = (f"{base}/api/data/list/source/{urllib.parse.quote(rel.lstrip('/'))}"
                   f"?limit={page}&offset={offset}")
            if suffix:
                url += f"&suffix={urllib.parse.quote(suffix)}"
            payload = _api_call(url, token)
            entries = payload.get("entries") or []
            out.extend(str(e.get("name")) for e in entries)
            if not payload.get("truncated") or not entries:
                break
            offset += len(entries)
        return out
    except (DataLinkError, json.JSONDecodeError):
        return []


# --------------------------------------------------------------------- 自检
def verify(root: Path | None = None) -> dict[str, Any]:
    """连通性自检：本地根可读？接口可达且鉴权通过？

    返回逐项结果，前端直接展示；不做「猜测式成功」。
    """
    cfg = resolve(root)
    out: dict[str, Any] = {"mode": cfg["mode"],
                           "effective_mode": cfg["effective_mode"],
                           "local": {"ok": False, "detail": ""},
                           "api": {"ok": False, "detail": ""},
                           "platform": {"ok": False, "detail": ""}}

    # ⓪ 写入根：产物能不能落盘
    write_root = platform_root()
    try:
        write_root.mkdir(parents=True, exist_ok=True)
        probe = write_root / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        # 以 root 运行时「写入成功」和 os.access 都会绕过权限位，
        # 只读挂载/只读权限目录会被误判成可写，部署后静默丢产物。
        # 这里直接读目录的 st_mode 判断写位，root 也绕不过。
        mode = write_root.stat().st_mode
        writable_bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
        if not (mode & writable_bits):
            raise PermissionError("目录缺少写权限位")
        out["platform"] = {
            "ok": True,
            "detail": f"可写：{write_root}",
            "path": str(write_root),
            "bootstrap": str(bootstrap_root()),
        }
    except (OSError, PermissionError) as exc:
        out["platform"] = {
            "ok": False,
            "detail": f"不可写：{write_root}（{type(exc).__name__}）",
            "path": str(write_root),
        }

    # ① 本地根
    raw = cfg.get("source_root") or ""
    path = Path(raw).expanduser() if raw else None
    if not raw:
        out["local"] = {"ok": False,
                        "detail": "未配置 source_root（在 conf/main.conf 中设置 DR_PLATFORM_ROOT）"}
    elif not path.is_dir():
        out["local"] = {"ok": False,
                        "detail": f"目录不存在：{raw}（请检查 conf/main.conf 的 DR_PLATFORM_ROOT）"}
    else:
        probe = path / "04_hot_library" / "2277" / "current"
        meta = path / "00_meta" / "2277" / "snapshots"
        out["local"] = {
            "ok": True,
            "detail": f"可读（爆款库指针{'有' if probe.is_file() else '无'} · "
                      f"meta 目录{'有' if meta.is_dir() else '无'}）",
            "library_pointer": probe.is_file(),
            "meta_dir": meta.is_dir(),
        }

    # ② 接口
    url = cfg.get("api_url") or ""
    if not url:
        out["api"] = {"ok": False, "detail": "未配置 api_url"}
    else:
        try:
            # 端点：/api/data/healthz（与 data_api 的挂载前缀一致）
            data = _api_call(f"{url}/api/data/healthz", cfg.get("_token") or "",
                             timeout=15)
            roots = data.get("roots") or {}
            ready = [k for k, v in roots.items() if isinstance(v, dict) and v.get("exists")]
            out["api"] = {
                "ok": bool(ready),
                "detail": (f"可达（{len(ready)}/{len(roots)} 个根可读）"
                           if roots else "可达，但未暴露任何根"),
                "roots": [{"name": k, "path": (v or {}).get("path"),
                           "exists": (v or {}).get("exists")} for k, v in roots.items()],
                "token_required": data.get("token_required"),
            }
        except DataLinkError as exc:
            out["api"] = {"ok": False, "detail": str(exc)}
        except (json.JSONDecodeError, UnicodeDecodeError):
            out["api"] = {"ok": False, "detail": "接口返回非 JSON"}

    out["ok"] = bool(out["platform"]["ok"]) and (out["local"]["ok"] or out["api"]["ok"])
    out["checked_at"] = _now()
    return out


def _now() -> str:
    import datetime as dt
    return dt.datetime.now().isoformat(timespec="seconds")
