"""通用数据 MCP：把集中数据仓库（及本地镜像）暴露成可复用的只读工具。

定位
----
这是**跨技能复用的数据底座**，不绑任何单一业务。后续任何 skill 只要按
``04_hot_library`` / ``00_meta`` 等目录约定取数，都可以用它，而不必自己
实现文件读取、指针解析、大文件分段下载。

设计要点
--------
1. **只读**：只接受 ``root`` + ``相对路径``，`resolve()` 后必须在根内。
2. **双根并存**：``source`` 指集中仓库（本机可见 Ceph），``mirror`` 指本地镜像
   （目标环境由同步器维护）。两者目录结构一致，调用方可互换。
3. **高层语义与底层文件都提供**：既能 ``read_json("source", ".../current")``，
   也能直接 ``catalog`` 拿业务可用的候选簇——后者避免每个技能重写一遍
   「加载 886 MB 库 → 筛选 → 摘要」的逻辑。
4. **返回量受控**：大库永不整份返回；``catalog`` 只回候选摘要（实测 5 条 6.8 KB），
   ``struct`` 只在明确请求某个簇时返回该簇的字段。

传输
----
同时支持 stdio（本地进程）与 streamable-http（跨主机复用），
见 ``server/data_mcp_app.py``。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

#: 允许暴露的根；名字 → 环境变量（按顺序取第一个存在的）
ROOT_ENV = {
    "source": ("DR_DATA_SOURCE_ROOT",),
    "mirror": ("DR_MIRROR_ROOT",),
    "platform": ("DR_PLATFORM_ROOT",),
}
DEFAULT_ROOTS: dict[str, str] = {}
FORMS = (2277, 311, 711, 712)
MAX_INLINE = 8 << 20

mcp = MCPServer(
    name="dr-data",
    version="0.1.0",
    instructions=(
        "集中数据仓库的只读访问层。先 dr_data_roots 看有哪些根，"
        "再用 dr_data_stat / dr_data_read 取具体文件；"
        "爆款库请优先用 dr_data_catalog（只回候选摘要，不加载整库），"
        "需要某个簇的完整字段时用 dr_data_struct。"
        "所有路径都相对于根，不接受绝对路径。"
    ),
)


# --------------------------------------------------------------------- 基础
def _roots() -> dict[str, Path]:
    out: dict[str, Path] = {}
    raw = (os.environ.get("DR_DATA_ROOTS") or "").strip()
    pairs = []
    if raw:
        for item in raw.split(";"):
            if "=" in item:
                name, _, path = item.partition("=")
                pairs.append((name.strip(), path.strip()))
    if not pairs:
        for name, keys in ROOT_ENV.items():
            for key in keys:
                val = (os.environ.get(key) or "").strip()
                if val:
                    pairs.append((name, val))
                    break
        if not pairs:
            pairs = list(DEFAULT_ROOTS.items())
    for name, path in pairs:
        p = Path(path).expanduser()
        if p.is_dir():
            out[name] = p.resolve()
    return out


class _BadPath(ValueError):
    pass


def _split(rel: str) -> list[str]:
    rel = (rel or "").strip().lstrip("/")
    if not rel:
        return []
    norm = os.path.normpath(rel)
    if norm == ".." or norm.startswith("../") or "/../" in f"/{norm}/":
        raise _BadPath("路径不允许包含 '..'")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    for p in parts:
        if p.startswith("."):
            raise _BadPath(f"拒绝访问隐藏路径：{p}")
    return parts


def _resolve(root: str, rel: str) -> Path:
    roots = _roots()
    if root not in roots:
        raise ValueError(f"未知根：{root}（可用：{list(roots)}）")
    base = roots[root]
    target = base.joinpath(*_split(rel)).resolve()
    if target != base and base not in target.parents:
        raise _BadPath("路径越界（符号链接指向根外）")
    return target


def _ref(ref: str) -> tuple[str, str, Path]:
    """``根名/相对路径`` → (根名, 相对路径, 绝对路径)。"""
    ref = (ref or "").strip().lstrip("/")
    name, _, rel = ref.partition("/")
    return name, rel, _resolve(name, rel)


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _err(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message, **extra}


def _etag(p: Path) -> str:
    try:
        st = p.stat()
    except OSError:
        return ""
    return '"' + hashlib.sha1(f"{p}:{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:20] + '"'


# --------------------------------------------------------------------- 工具
@mcp.tool()
def dr_data_roots() -> dict:
    """列出可用的数据根及其路径（只读）。

    返回 ``roots[].name`` 与 ``path``。``source`` 是集中仓库，``mirror`` 是本地镜像，
    两者目录结构一致；目标环境通常只有 ``mirror``。
    """
    try:
        roots = _roots()
        return _ok({"roots": [{"name": n, "path": str(p)} for n, p in roots.items()]})
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


@mcp.tool()
def dr_data_stat(ref: str) -> dict:
    """查看文件或目录的元信息（大小、mtime、etag），不读内容。

    ``ref`` 形如 ``source/04_hot_library/2277/current``。
    判断「文件有没有变」用返回的 ``etag``，比拉全文便宜。
    """
    try:
        name, rel, target = _ref(ref)
        if not target.exists():
            return _err("E04", f"不存在：{ref}")
        if target.is_dir():
            n = sum(1 for _ in os.scandir(target))
            return _ok({"root": name, "path": rel, "type": "dir", "entries": n})
        st = target.stat()
        return _ok({"root": name, "path": rel, "type": "file",
                    "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "etag": _etag(target)})
    except _BadPath as exc:
        return _err("E02", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


@mcp.tool()
def dr_data_list(ref: str, limit: int = 200, offset: int = 0, suffix: str = "") -> dict:
    """列目录（单层、分页）。``suffix`` 可按后缀过滤，如 ``.json``。

    返回 ``truncated=true`` 时用 ``offset`` 继续翻页；十万级目录也能安全遍历。
    """
    try:
        name, rel, target = _ref(ref)
        if not target.is_dir():
            return _err("E04", f"不是目录：{ref}")
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        items: list[dict[str, Any]] = []
        seen = 0
        truncated = False
        with os.scandir(target) as it:
            for entry in it:
                if suffix and not entry.name.endswith(suffix):
                    continue
                if seen < offset:
                    seen += 1
                    continue
                if len(items) >= limit:
                    truncated = True
                    break
                seen += 1
                try:
                    if entry.is_dir(follow_symlinks=False):
                        items.append({"name": entry.name, "type": "dir"})
                    else:
                        st = entry.stat(follow_symlinks=False)
                        items.append({"name": entry.name, "type": "file",
                                      "bytes": st.st_size, "mtime_ns": st.st_mtime_ns})
                except OSError:
                    continue
        return _ok({"root": name, "path": rel, "count": len(items),
                    "offset": offset, "truncated": truncated, "entries": items})
    except _BadPath as exc:
        return _err("E02", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


@mcp.tool()
def dr_data_read(ref: str, max_bytes: int = 262144, offset: int = 0) -> dict:
    """读文件内容（默认最多 256 KB，可用 ``offset`` 分段续读）。

    小文件（指针、manifest、样例标注）直接返回文本；大文件返回 ``truncated=true``
    与下一段 ``next_offset``。**不要用它读 886 MB 的爆款库**——用 ``dr_data_catalog``。
    """
    try:
        name, rel, target = _ref(ref)
        if not target.is_file():
            return _err("E04", f"不是文件：{ref}")
        size = target.stat().st_size
        cap = max(1, min(int(max_bytes), MAX_INLINE))
        offset = max(0, int(offset))
        with target.open("rb") as fh:
            if offset:
                fh.seek(offset)
            raw = fh.read(cap)
        end = offset + len(raw)
        out = {"root": name, "path": rel, "bytes": size,
               "offset": offset, "returned": len(raw),
               "truncated": end < size,
               "etag": _etag(target)}
        if end < size:
            out["next_offset"] = end
        try:
            out["text"] = raw.decode("utf-8")
        except UnicodeDecodeError:
            import base64
            out["base64"] = base64.b64encode(raw).decode("ascii")
        return _ok(out)
    except _BadPath as exc:
        return _err("E02", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


@mcp.tool()
def dr_data_read_json(ref: str) -> dict:
    """读一个 JSON 文件并解析（指针、manifest 这类小文件用它）。"""
    res = dr_data_read(ref, max_bytes=MAX_INLINE)
    if not res.get("ok"):
        return res
    data = res["data"]
    if data.get("truncated"):
        return _err("E01", f"文件过大（{data['bytes']} 字节），请用 dr_data_read 分段读取")
    try:
        return _ok({"root": data["root"], "path": data["path"],
                    "json": json.loads(data.get("text") or "")})
    except json.JSONDecodeError as exc:
        return _err("E01", f"不是合法 JSON：{exc}")


@mcp.tool()
def dr_data_library_status(root: str = "", form: int = 0) -> dict:
    """爆款库当前版本（base 日期 + 变更集），不加载整库。

    ``root`` 留空自动挑 ``mirror`` 优先（目标环境）或 ``source``。
    这是「现在用的是哪天的库」的唯一权威答案。
    """
    try:
        roots = _roots()
        name = root or ("mirror" if "mirror" in roots else
                        "source" if "source" in roots else "")
        if name not in roots:
            return _err("E04", f"没有可用的数据根：{list(roots)}")
        forms = [int(form)] if form else list(FORMS)
        rows: dict[str, Any] = {}
        for tid in forms:
            rel = f"04_hot_library/{tid}/current"
            try:
                ptr = json.loads(_resolve(name, rel).read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                rows[str(tid)] = {"form": tid, "error": f"{type(exc).__name__}: {exc}"}
                continue
            base = str(ptr.get("base_date") or "")
            base_rel = f"04_hot_library/{tid}/base/{base}/clustered.json"
            try:
                st = _resolve(name, base_rel).stat()
                base_info = {"exists": True, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns}
            except OSError:
                base_info = {"exists": False}
            meta_date = ""
            try:
                mp = json.loads(_resolve(name, f"00_meta/{tid}/current").read_text(encoding="utf-8"))
                meta_date = str(mp.get("date") or "")
            except Exception:  # noqa: BLE001
                pass
            rows[str(tid)] = {"form": tid, "base_date": base,
                              "changes": [str(c) for c in (ptr.get("changes") or [])],
                              "base": base_info, "meta_date": meta_date}
        return _ok({"root": name, "forms": rows})
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


@mcp.tool()
def dr_data_catalog(root: str = "", form: int = 2277, l1: str = "",
                    limit: int = 5, want_keys: bool = True) -> dict:
    """从爆款库挑候选簇并返回摘要（**不返回整库，也不返回完整 struct**）。

    这是给「衍生/改写/复刻」类技能用的高层入口：它承担了原本每个技能都要
    重写一遍的「加载 886 MB 库 → 按类目筛选 → 排序 → 生成原图链接」逻辑，
    返回量很小（实测 5 条候选约 6.8 KB）。

    - ``l1``：一级类目名；留空则返回库内类目总数与 top 类目，便于先探路
    - ``want_keys``：是否附带该形态的字段键序（生成正文时必需）
    """
    try:
        from dr_mcp.industry_derive import source as S
        from dr_mcp.industry_derive.paths import Workspace

        roots = _roots()
        name = root or ("mirror" if "mirror" in roots else
                        "source" if "source" in roots else "")
        if name not in roots:
            return _err("E04", f"没有可用的数据根：{list(roots)}")
        data_root = roots[name]
        ws = Workspace(
            platform_root=Path(os.environ.get("DR_PLATFORM_ROOT") or "/data/dr/var"),
            user_id=os.environ.get("DR_USER_ID") or "shared",
            data_root=data_root,
        )
        index = S.build_index(ws, int(form), {"source_blockers": []})
        cats = index.get("categories") or {}
        if not l1:
            top = sorted(cats.items(), key=lambda kv: -len((kv[1] or {}).get("candidates") or []))[:20]
            return _ok({"form": int(form), "data_root": str(data_root),
                        "base_date": index.get("base_date"),
                        "categories": len(cats),
                        "top_categories": [{"category": k, "candidates": len((v or {}).get("candidates") or [])}
                                           for k, v in top]})
        spec = {"l1": l1, "prefixes": [l1]}
        sel = S.select_references(index, spec, form=int(form), limit=int(limit))
        keys = []
        if want_keys:
            for row in index.get("key_sets") or []:
                if (sel.get("refs") or [{}])[0].get("n_fields") == row.get("n_fields"):
                    keys = row.get("keys") or []
                    break
            if not keys and (index.get("key_sets") or []):
                keys = (index["key_sets"][0].get("keys") or [])
        return _ok({"form": int(form), "data_root": str(data_root), "l1": l1,
                    "base_date": index.get("base_date"),
                    "available": sel.get("available"), "required": sel.get("required"),
                    "pool": sel.get("pool"), "refs": sel.get("refs"),
                    "keys": keys})
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


@mcp.tool()
def dr_data_struct(root: str = "", form: int = 2277, cluster_id: str = "") -> dict:
    """取指定簇的完整模板字段（64 个中文长字段），生成正文时用。

    与 ``dr_data_catalog`` 配套：catalog 给候选摘要，这里按 ``cluster_id``
    取该簇的完整 ``struct``。一次只回一个簇，避免把整库带进上下文。
    """
    try:
        from dr_mcp.industry_derive import source as S

        roots = _roots()
        name = root or ("mirror" if "mirror" in roots else
                        "source" if "source" in roots else "")
        if name not in roots:
            return _err("E04", f"没有可用的数据根：{list(roots)}")
        library, meta = S._load_library(roots[name], int(form))
        target = str(cluster_id or "").strip()
        for category, payload in library.items():
            for entry in (payload or {}).get("understand_topN") or []:
                if str(entry.get("cluster_id") or "") != target:
                    continue
                struct = (((entry.get("generate_examples") or {}).get("example_1") or {})
                          .get("struct") or {})
                return _ok({"form": int(form), "cluster_id": target, "category": category,
                            "base_date": meta.get("base_date"),
                            "keys": list(struct), "struct": struct,
                            "creative_ids": [str(c) for c in (entry.get("creative_ids") or [])[:5]]})
        return _err("E04", f"库里没有该簇：{target}")
    except Exception as exc:  # noqa: BLE001
        return _err("E05", f"{type(exc).__name__}: {exc}")


def build() -> MCPServer:
    return mcp


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
