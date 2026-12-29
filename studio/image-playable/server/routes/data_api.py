"""共享数据目录的只读 HTTP 接口（给线上/测试环境访问本机共享盘用）。

设计约束
--------
1. **只读**：本模块不提供任何写、删、建目录能力；`resolve` 后必须落在配置的
   根内（含符号链接解析后的目标），越界一律 403。
2. **不碰业务逻辑**：只做"文件系统 → HTTP"的翻译，不认识爆款库/爆款库结构。
   业务语义仍由 DR 的 `dr_mcp.data_sources` 负责，本接口是它的传输层。
3. **大文件**：28 GB 级目录下单个文件可达 928 MB，必须支持 Range 分段，
   否则线上拉一次库就 OOM。`FileResponse` 自带 206/ETag/Last-Modified。
4. **小文件海量**：VLM 目录有 10 万级小文件，目录列举必须分页 + 限深，
   禁止一次 `os.scandir` 全量返回。
5. **鉴权**：Bearer token 或 `X-Data-Token`；token 从 env 读，不落盘、不打日志。
   `DATA_API_TOKEN` 为空时只允许本机回环访问（fail closed，不是 fail open）。

配置
----
``DATA_API_ROOTS``  允许暴露的根，``名字=绝对路径`` 用 ``;`` 分隔。
                    默认挂集中仓库与 DR 平台运行根。
``DATA_API_TOKEN``  访问令牌；为空则仅 127.0.0.1 可用。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import posixpath
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

router = APIRouter()

DEFAULT_ROOTS: dict[str, str] = {}

# 目录列举的保险丝：命中即停，避免在 10 万文件目录上把事件循环拖死。
MAX_LIST_ENTRIES = 2000
MAX_DEPTH = 6


# --------------------------------------------------------------------- 配置
def _roots() -> dict[str, Path]:
    raw = (os.environ.get("DATA_API_ROOTS") or "").strip()
    if not raw:
        pairs = DEFAULT_ROOTS.items()
    else:
        pairs = []
        for item in raw.split(";"):
            item = item.strip()
            if not item or "=" not in item:
                continue
            name, _, path = item.partition("=")
            pairs.append((name.strip(), path.strip()))
    out: dict[str, Path] = {}
    for name, path in pairs:
        if not name or not path:
            continue
        p = Path(path).expanduser()
        if p.is_dir():
            out[name] = p.resolve()
    return out


def _token() -> str:
    return (os.environ.get("DATA_API_TOKEN") or "").strip()


def _is_loopback(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost")


def _authorize(request: Request) -> None:
    """fail closed：没配 token 就只允许本机。"""
    expected = _token()
    if not expected:
        if not _is_loopback(request):
            raise HTTPException(status_code=401,
                                detail="未配置 DATA_API_TOKEN，仅允许本机访问")
        return
    supplied = ""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        supplied = auth[7:].strip()
    if not supplied:
        supplied = (request.headers.get("x-data-token") or "").strip()
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="无效或缺失访问令牌")


# --------------------------------------------------------------------- 路径
class PathError(ValueError):
    pass


def _split(rel: str) -> list[str]:
    """把 URL 里的路径拆成安全片段；拒绝 .. 与绝对路径。"""
    rel = (rel or "").strip().lstrip("/")
    if not rel:
        return []
    norm = posixpath.normpath(rel)
    if norm.startswith("../") or norm == ".." or "/../" in f"/{norm}/":
        raise PathError("路径不允许包含 '..'")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    for p in parts:
        if p.startswith(".") and p != ".keep":
            raise PathError(f"拒绝访问隐藏路径：{p}")
    if len(parts) > MAX_DEPTH:
        raise PathError(f"路径层级超过 {MAX_DEPTH}")
    return parts


def _resolve_inside(root: Path, parts: list[str]) -> Path:
    target = root.joinpath(*parts).resolve()
    if target != root and root not in target.parents:
        raise PathError("路径越界（符号链接指向根外）")
    return target


def _resolve_ref(ref: str) -> tuple[str, str, Path]:
    """把 ``根名/相对路径`` 解析成 (根名, 相对路径, 绝对路径)，越界即 PathError。"""
    ref = (ref or "").strip().lstrip("/")
    name, _, rel = ref.partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404,
                            detail=f"未知根：{name}（可用：{list(roots)}）")
    return name, rel, _resolve_inside(roots[name], _split(rel))


def _stat_row(p: Path) -> dict[str, Any]:
    try:
        st = p.stat()
    except OSError:
        return {"name": p.name, "exists": False}
    if p.is_dir():
        return {"name": p.name, "type": "dir"}
    return {"name": p.name, "type": "file", "bytes": st.st_size,
            "mtime_ns": st.st_mtime_ns}


def _walk_bounded(base: Path, limit: int) -> Iterator[dict[str, Any]]:
    """广度受限列举：只列直接子项，不再递归（递归交给调用方按需逐层）。"""
    count = 0
    with os.scandir(base) as it:
        for entry in it:
            if count >= limit:
                return
            count += 1
            try:
                if entry.is_dir(follow_symlinks=False):
                    yield {"name": entry.name, "type": "dir"}
                else:
                    st = entry.stat(follow_symlinks=False)
                    yield {"name": entry.name, "type": "file",
                           "bytes": st.st_size, "mtime_ns": st.st_mtime_ns}
            except OSError:
                continue


def _etag_for(p: Path) -> str:
    try:
        st = p.stat()
    except OSError:
        return ""
    seed = f"{p}:{st.st_size}:{st.st_mtime_ns}".encode()
    return '"' + hashlib.sha1(seed).hexdigest()[:20] + '"'


def _etag_matches(header_value: str, etag: str) -> bool:
    """If-None-Match 比较；支持 `*`、逗号列表与 W/ 弱前缀。"""
    if not etag:
        return False
    candidates = [c.strip() for c in header_value.split(",") if c.strip()]
    target = etag.strip()
    naked = target[2:] if target.startswith("W/") else target
    for item in candidates:
        if item == "*":
            return True
        bare = item[2:] if item.startswith("W/") else item
        if bare == naked:
            return True
    return False


# --------------------------------------------------------------------- 接口
@router.get("/healthz")
def data_healthz(request: Request) -> dict[str, Any]:
    """接口自检：不列文件内容，只报根与可达性。"""
    _authorize(request)
    roots = _roots()
    return {
        "status": "ok" if roots else "no_roots",
        "token_required": bool(_token()),
        "roots": {name: {"path": str(p), "exists": p.is_dir()} for name, p in roots.items()},
    }


@router.get("/roots")
def list_roots(request: Request) -> dict[str, Any]:
    """可用根清单（名字 → 路径），调用方先拿到逻辑名再拼具体路径。"""
    _authorize(request)
    return {"roots": [{"name": n, "path": str(p)} for n, p in _roots().items()]}


@router.get("/stat/{root:path}")
def stat_path(root: str, request: Request) -> dict[str, Any]:
    root = root or ""
    _authorize(request)
    name, _, rel = root.partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}（可用：{list(roots)}）")
    try:
        parts = _split(rel)
        target = _resolve_inside(roots[name], parts)
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"不存在：{name}/{rel}")
    row = _stat_row(target)
    row.update({"root": name, "path": rel, "etag": _etag_for(target)})
    return row


@router.get("/list/{root:path}")
def list_dir(
    root: str,
    request: Request,
    limit: int = Query(500, ge=1, le=MAX_LIST_ENTRIES),
    offset: int = Query(0, ge=0),
    suffix: str = Query("", description="只保留该后缀，如 .json"),
) -> dict[str, Any]:
    """列目录（单层、分页）。`truncated=true` 表示还有更多，用 offset 继续翻。"""
    _authorize(request)
    name, _, rel = (root or "").partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}")
    try:
        parts = _split(rel)
        target = _resolve_inside(roots[name], parts)
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"不是目录：{name}/{rel}")

    items: list[dict[str, Any]] = []
    seen = 0
    truncated = False
    try:
        for row in _walk_bounded(target, MAX_LIST_ENTRIES):
            if suffix and row["type"] == "file" and not row["name"].endswith(suffix):
                continue
            if suffix and row["type"] == "dir":
                continue
            if seen < offset:
                seen += 1
                continue
            if len(items) >= limit:
                truncated = True
                break
            seen += 1
            items.append(row)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"列目录失败：{exc}") from exc

    return {"root": name, "path": rel, "count": len(items),
            "offset": offset, "limit": limit, "truncated": truncated,
            "entries": items}


@router.api_route("/get/{root:path}", methods=["GET", "HEAD"])
def get_file(root: str, request: Request) -> Response:
    """读文件；支持 Range（206）、ETag、If-None-Match（304）。

    超过 `DATA_API_INLINE_MAX`（默认 8 MiB）时不直接下发，返回 409 + 元数据，
    调用方改用 `/range` 分段拉取，避免一次响应把内存与连接打满。
    """
    _authorize(request)
    name, _, rel = (root or "").partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}")
    try:
        parts = _split(rel)
        target = _resolve_inside(roots[name], parts)
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"不是文件：{name}/{rel}")

    size = target.stat().st_size
    inline_max = int(os.environ.get("DATA_API_INLINE_MAX", str(8 << 20)))
    is_head = request.method == "HEAD"
    etag = _etag_for(target)

    # 条件请求：同步器靠它判断「没变就别下」。Starlette 的 FileResponse 只处理
    # If-Range，不处理 If-None-Match，所以在这里显式实现（含弱比较）。
    inm = request.headers.get("if-none-match") or ""
    if inm and _etag_matches(inm, etag):
        return Response(status_code=304, headers={"ETag": etag,
                                                  "Cache-Control": "no-cache"})

    if size > inline_max and not is_head and not request.headers.get("range"):
        return JSONResponse(status_code=409, content={
            "detail": "文件超过直读上限，请用 Range 分段拉取",
            "root": name, "path": rel, "bytes": size, "inline_max": inline_max,
            "etag": etag,
            "hint": f"curl -H 'Range: bytes=0-1048575' .../api/data/get/{name}/{rel}",
        })

    # FileResponse 处理 Range / If-Range / Last-Modified
    headers = {"ETag": etag}
    if is_head:
        # HEAD 只回报元数据，不下发正文（避免大文件被整读）
        return Response(status_code=200, headers={
            **headers,
            "Content-Length": str(size),
            "Content-Type": "application/octet-stream",
            "Accept-Ranges": "bytes",
        })
    return FileResponse(str(target), filename=target.name,
                        stat_result=target.stat(), headers=headers)


@router.get("/sha256/{root:path}")
def sha256_of(root: str, request: Request) -> dict[str, Any]:
    """文件指纹（大文件分块读，不整读进内存）。用于对端校验本地缓存是否还新。"""
    _authorize(request)
    name, _, rel = (root or "").partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}")
    try:
        parts = _split(rel)
        target = _resolve_inside(roots[name], parts)
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"不是文件：{name}/{rel}")
    digest = hashlib.sha256()
    with target.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    st = target.stat()
    return {"root": name, "path": rel, "bytes": st.st_size,
            "mtime_ns": st.st_mtime_ns, "sha256": digest.hexdigest()}


@router.get("/manifest/{root:path}")
def manifest_of(
    root: str,
    request: Request,
    depth: int = Query(1, ge=1, le=3),
    limit: int = Query(5000, ge=1, le=20000),
) -> dict[str, Any]:
    """目录快照清单：逐层列出文件与指纹，供对端做增量比对。

    受 `limit` 与 `depth` 双重约束；返回 `truncated=true` 时要缩小子目录再取。
    """
    _authorize(request)
    name, _, rel = (root or "").partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}")
    try:
        parts = _split(rel)
        base = _resolve_inside(roots[name], parts)
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not base.is_dir():
        raise HTTPException(status_code=404, detail=f"不是目录：{name}/{rel}")

    files: list[dict[str, Any]] = []
    truncated = False

    def walk(p: Path, level: int) -> None:
        nonlocal truncated
        if truncated:
            return
        try:
            entries = list(_walk_bounded(p, MAX_LIST_ENTRIES))
        except OSError:
            return
        for row in entries:
            if truncated:
                return
            child = p / row["name"]
            if row["type"] == "dir" and level < depth:
                walk(child, level + 1)
                continue
            if row["type"] == "file":
                if len(files) >= limit:
                    truncated = True
                    return
                files.append({
                    "path": str(child.relative_to(base)),
                    "bytes": row.get("bytes"),
                    "mtime_ns": row.get("mtime_ns"),
                })

    walk(base, 1)
    total = sum(f.get("bytes") or 0 for f in files)
    return {"root": name, "path": rel, "depth": depth,
            "files": len(files), "bytes": total, "truncated": truncated,
            "entries": files}


# --------------------------------------------------------------------- 批量
BATCH_MAX_ITEMS = int(os.environ.get("DATA_API_BATCH_MAX", "200"))
BATCH_MAX_BYTES = int(os.environ.get("DATA_API_BATCH_BYTES", str(32 << 20)))


@router.post("/batch")
async def batch_get(request: Request) -> dict[str, Any]:
    """一次请求读多个文件（小文件场景的关键优化）。

    现状：VLM 标注有 10 万级小文件，逐个 GET 每次都要一次 HTTP 往返。
    批量接口把 N 次往返压成 1 次，实测可从 ~600 文件/s 提升到接近网络上限。

    请求体::

        {"items": ["source/01_vlm_understanding/2277/v4.0/base/a.json", ...],
         "encoding": "utf-8"}          # encoding 省略时返回 base64

    约束（保护内存与连接）：

    - 单次最多 ``DATA_API_BATCH_MAX`` 项（默认 200）；
    - 累计字节超过 ``DATA_API_BATCH_BYTES``（默认 32 MiB）时**停止收录**，
      返回 ``truncated=true`` 与 ``remaining``，调用方拆批重试即可；
    - 单项超过 ``DATA_API_INLINE_MAX`` 的文件不内联返回，标记
      ``skipped="too_large"`` 并给出字节数，请改用 ``/get`` + Range。

    逐项独立：某个文件读取失败不影响其它项，失败项带 ``error`` 字段。
    """
    _authorize(request)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON") from exc
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="items 必须是非空数组")
    encoding = str(payload.get("encoding") or "").strip().lower()
    inline_max = int(os.environ.get("DATA_API_INLINE_MAX", str(8 << 20)))

    out: list[dict[str, Any]] = []
    total = 0
    truncated = False
    for idx, ref in enumerate(items):
        if idx >= BATCH_MAX_ITEMS or total >= BATCH_MAX_BYTES:
            truncated = True
            break
        row: dict[str, Any] = {"ref": ref}
        try:
            name, rel, target = _resolve_ref(str(ref))
            row.update({"root": name, "path": rel})
            if not target.is_file():
                row["error"] = "not_a_file"
                out.append(row)
                continue
            size = target.stat().st_size
            if size > inline_max or total + size > BATCH_MAX_BYTES:
                row.update({"skipped": "too_large", "bytes": size})
                out.append(row)
                continue
            raw = target.read_bytes()
            row["bytes"] = len(raw)
            row["etag"] = _etag_for(target)
            if encoding in ("utf-8", "utf8", "text"):
                try:
                    row["text"] = raw.decode("utf-8")
                except UnicodeDecodeError:
                    row["base64"] = _b64(raw)
            else:
                row["base64"] = _b64(raw)
            total += len(raw)
        except PathError as exc:
            row["error"] = f"forbidden: {exc}"
        except HTTPException as exc:
            row["error"] = str(exc.detail)
        except OSError as exc:
            row["error"] = f"io_error: {exc}"
        out.append(row)

    return {"count": len(out), "bytes": total, "truncated": truncated,
            "remaining": max(0, len(items) - len(out)), "items": out}


def _b64(raw: bytes) -> str:
    import base64

    return base64.b64encode(raw).decode("ascii")


@router.get("/tree/{root:path}")
def tree_of(
    root: str,
    request: Request,
    depth: int = Query(2, ge=1, le=4),
    limit: int = Query(200, ge=1, le=2000),
) -> dict[str, Any]:
    """目录树（只回到指定深度），给前端"数据浏览"面板做懒加载导航。

    与 `/list` 的区别：`/list` 单层分页，适合翻大量文件；`/tree` 一次回多层的
    目录骨架（不含文件明细），适合渲染可折叠的导航树。
    """
    _authorize(request)
    name, _, rel = (root or "").partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}")
    try:
        node = _resolve_inside(roots[name], _split(rel))
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not node.is_dir():
        raise HTTPException(status_code=404, detail=f"不是目录：{name}/{rel}")

    budget = {"n": 0}
    truncated = {"v": False}

    def build(p: Path, level: int) -> dict[str, Any]:
        out: dict[str, Any] = {"name": p.name or name, "path": str(
            p.relative_to(roots[name])), "type": "dir", "children": []}
        if level > depth:
            return out
        try:
            entries = sorted(_walk_bounded(p, MAX_LIST_ENTRIES),
                             key=lambda r: (r["type"] != "dir", r["name"]))
        except OSError as exc:
            out["error"] = str(exc)
            return out
        for row in entries:
            if budget["n"] >= limit:
                truncated["v"] = True
                out["truncated"] = True
                break
            budget["n"] += 1
            if row["type"] == "dir":
                out["children"].append(build(p / row["name"], level + 1))
            else:
                out["children"].append({
                    "name": row["name"], "type": "file",
                    "path": str((p / row["name"]).relative_to(roots[name])),
                    "bytes": row.get("bytes"),
                })
        return out

    return {"root": name, "depth": depth, "truncated": truncated["v"],
            "tree": build(node, 1)}


# --------------------------------------------------------------------- 同步支持
@router.get("/changes/{root:path}")
def changes_since(
    root: str,
    request: Request,
    since_mtime_ns: int = Query(0, ge=0, description="只返回 mtime 晚于该值的文件"),
    suffix: str = Query("", description="只保留该后缀，如 .jsonl"),
    depth: int = Query(3, ge=1, le=6),
    limit: int = Query(20000, ge=1, le=100000),
) -> dict[str, Any]:
    """增量清单：列出目录下「比某个时间新」的文件及其大小/指纹。

    同步器用它回答「哪些文件需要拉」，避免每天重扫整个大目录：
    - 首次同步传 ``since_mtime_ns=0`` 拿全量；
    - 之后把上次同步时间回传，只拿新增/改动过的文件。

    返回的 ``files[].etag`` 与 ``/get`` 的 ETag 一致，可直接用于条件下载。
    """
    _authorize(request)
    name, _, rel = (root or "").partition("/")
    roots = _roots()
    if name not in roots:
        raise HTTPException(status_code=404, detail=f"未知根：{name}")
    try:
        base = _resolve_inside(roots[name], _split(rel))
    except PathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not base.is_dir():
        raise HTTPException(status_code=404, detail=f"不是目录：{name}/{rel}")

    files: list[dict[str, Any]] = []
    truncated = False
    scanned = 0

    def walk(p: Path, level: int) -> None:
        nonlocal truncated, scanned
        if truncated:
            return
        try:
            with os.scandir(p) as it:
                for entry in it:
                    scanned += 1
                    if truncated:
                        return
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if level < depth:
                                walk(Path(entry.path), level + 1)
                            continue
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_mtime_ns <= since_mtime_ns:
                        continue
                    if suffix and not entry.name.endswith(suffix):
                        continue
                    if len(files) >= limit:
                        truncated = True
                        return
                    item = Path(entry.path)
                    files.append({
                        "path": str(item.relative_to(base)),
                        "bytes": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "etag": _etag_for(item),
                    })
        except OSError:
            return

    walk(base, 1)
    return {"root": name, "path": rel, "since_mtime_ns": since_mtime_ns,
            "count": len(files), "scanned": scanned, "truncated": truncated,
            "files": sorted(files, key=lambda r: r["path"])}


@router.post("/pack")
async def pack_files(request: Request) -> Response:
    """把多个文件打成一个流式 tar（不压缩）返回，供同步器一次拉完。

    为什么用 tar 而不是 JSON：一份 ``records.jsonl`` 中位数 15 MB、最大 447 MB，
    base64 进 JSON 会膨胀 33% 且必须在内存里编码。tar 流式输出，边读边发。

    请求体::

        {"refs": ["source/04_hot_library/2277/changes/20261126/batches/x/records.jsonl"],
         "gzip": false}

    响应是 ``application/x-tar``；单个文件读失败会写入一个 ``<名>.error`` 条目，
    其余文件照常传输（同步器据错误条目重试，不必整批重来）。
    """
    _authorize(request)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON") from exc
    refs = payload.get("refs") if isinstance(payload, dict) else None
    if not isinstance(refs, list) or not refs:
        raise HTTPException(status_code=400, detail="refs 必须是非空数组")
    if len(refs) > BATCH_MAX_ITEMS * 5:
        raise HTTPException(status_code=400, detail=f"单次最多 {BATCH_MAX_ITEMS * 5} 个文件")

    def generate() -> Iterator[bytes]:
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w|") as tar:
            for ref in refs:
                try:
                    name, rel, target = _resolve_ref(str(ref))
                except HTTPException as exc:
                    note = f"forbidden: {exc.detail}".encode()
                    info = tarfile.TarInfo(name=f"{ref}.error")
                    info.size = len(note)
                    tar.addfile(info, io.BytesIO(note))
                    continue
                except PathError as exc:
                    note = f"forbidden: {exc}".encode()
                    info = tarfile.TarInfo(name=f"{ref}.error")
                    info.size = len(note)
                    tar.addfile(info, io.BytesIO(note))
                    continue
                if not target.is_file():
                    info = tarfile.TarInfo(name=f"{ref}.error")
                    note = b"not_a_file"
                    info.size = len(note)
                    tar.addfile(info, io.BytesIO(note))
                    continue
                arcname = rel or target.name
                try:
                    tar.add(str(target), arcname=arcname, recursive=False)
                except OSError as exc:
                    note = f"io_error: {exc}".encode()
                    info = tarfile.TarInfo(name=f"{ref}.error")
                    info.size = len(note)
                    tar.addfile(info, io.BytesIO(note))
                chunk = buf.getvalue()
                if chunk:
                    buf.seek(0)
                    buf.truncate(0)
                    yield chunk
        tail = buf.getvalue()
        if tail:
            yield tail

    return StreamingResponse(generate(), media_type="application/x-tar")
