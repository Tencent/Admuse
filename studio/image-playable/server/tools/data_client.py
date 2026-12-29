"""共享数据接口的客户端（给线上/测试环境用）。

设计要点：本模块**只负责传输**，不认识爆款库结构。它返回的字节流可以直接
喂给 DR 的 `data_sources`（或任何按同一目录约定读文件的代码）。

    from server.tools.data_client import DataClient

    dc = DataClient("http://127.0.0.1:18090", token="...")
    print(dc.healthz())
    raw = dc.get("source", "04_hot_library/2277/current")      # bytes
    info = dc.stat("source", "04_hot_library/2277/current")     # dict
    rows = dc.listdir("source", "04_hot_library/2277/changes", limit=10)
    sha = dc.sha256("source", "00_meta/2277/snapshots/20261125.csv")

大文件（> `inline_max`）会自动走 Range 分段下载到本地文件，不会一次性读进内存：

    dc.download("source", "04_hot_library/2277/base/20261026/clustered.json",
                "/data/tmp/clustered.json")
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

DEFAULT_TIMEOUT = float(os.environ.get("DATA_API_TIMEOUT", "60"))


class DataApiError(RuntimeError):
    def __init__(self, status: int, detail: str, url: str = "") -> None:
        super().__init__(f"[{status}] {detail} ({url})")
        self.status = status
        self.detail = detail
        self.url = url


class DataClient:
    def __init__(self, base_url: str, token: str = "", timeout: float = DEFAULT_TIMEOUT) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token or os.environ.get("DATA_API_TOKEN", "")
        self.timeout = timeout
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout,
                                    headers=self._headers())

    def _headers(self) -> dict[str, str]:
        return {"X-Data-Token": self.token} if self.token else {}

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> DataClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ── 内部 ──
    def _url(self, *parts: str) -> str:
        return "/api/data/" + "/".join(p.strip("/") for p in parts if p)

    def _json(self, method: str, url: str, **kw: Any) -> dict[str, Any]:
        r = self._client.request(method, url, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text[:300])
            except Exception:
                detail = r.text[:300]
            raise DataApiError(r.status_code, str(detail), url)
        return r.json()

    # ── 元信息 ──
    def healthz(self) -> dict[str, Any]:
        return self._json("GET", self._url("healthz"))

    def roots(self) -> dict[str, Any]:
        return self._json("GET", self._url("roots"))

    def stat(self, root: str, path: str) -> dict[str, Any]:
        return self._json("GET", self._url("stat", root, path))

    def listdir(self, root: str, path: str = "", *, limit: int = 500, offset: int = 0,
                suffix: str = "") -> dict[str, Any]:
        return self._json("GET", self._url("list", root, path),
                          params={"limit": limit, "offset": offset, "suffix": suffix})

    def iter_dir(self, root: str, path: str = "", *, page: int = 500,
                 suffix: str = "") -> Iterator[dict[str, Any]]:
        """自动翻页的目录迭代器（10 万级目录也能安全遍历）。"""
        offset = 0
        while True:
            row = self.listdir(root, path, limit=page, offset=offset, suffix=suffix)
            yield from row.get("entries", [])
            if not row.get("truncated"):
                return
            offset += row.get("count", 0)
            if row.get("count", 0) == 0:
                return

    def sha256(self, root: str, path: str) -> dict[str, Any]:
        return self._json("GET", self._url("sha256", root, path))

    def manifest(self, root: str, path: str = "", *, depth: int = 1,
                 limit: int = 5000) -> dict[str, Any]:
        return self._json("GET", self._url("manifest", root, path),
                          params={"depth": depth, "limit": limit})

    # ── 读取 ──
    def get(self, root: str, path: str) -> bytes:
        """读整个文件。超过服务端直读上限会先拿 409 再自动分段下载。"""
        url = self._url("get", root, path)
        r = self._client.get(url)
        if r.status_code == 409:
            return b"".join(self.iter_chunks(root, path))
        if r.status_code >= 400:
            raise DataApiError(r.status_code, r.text[:300], url)
        return r.content

    def get_json(self, root: str, path: str) -> Any:
        import json

        return json.loads(self.get(root, path).decode("utf-8"))

    def iter_chunks(self, root: str, path: str, *, chunk: int = 4 << 20) -> Iterator[bytes]:
        """按 Range 分块读取；服务端支持 206，缺 Range 支持时会退化为一整块。"""
        url = self._url("get", root, path)
        meta = self._client.head(url)
        if meta.status_code >= 400:
            raise DataApiError(meta.status_code, meta.text[:300], url)
        total = int(meta.headers.get("content-length") or 0)
        if total == 0:
            body = self._client.get(url)
            if body.status_code >= 400:
                raise DataApiError(body.status_code, body.text[:300], url)
            yield body.content
            return
        start = 0
        while start < total:
            end = min(start + chunk - 1, total - 1)
            r = self._client.get(url, headers={"Range": f"bytes={start}-{end}"})
            if r.status_code not in (200, 206):
                raise DataApiError(r.status_code, r.text[:300], url)
            payload = r.content
            if not payload:
                break
            yield payload
            start += len(payload)

    def download(self, root: str, path: str, dest: str | Path,
                 *, chunk: int = 4 << 20) -> dict[str, Any]:
        """流式下载到本地文件，返回 sha256/size（便于与源端比对）。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        with tmp.open("wb") as fh:
            for block in self.iter_chunks(root, path, chunk=chunk):
                fh.write(block)
                digest.update(block)
                size += len(block)
        os.replace(tmp, dest)
        return {"path": str(dest), "bytes": size, "sha256": digest.hexdigest()}

    # ── 批量（小文件关键优化）──
    def batch(self, refs: list[str], *, encoding: str = "") -> dict[str, Any]:
        """一次往返读多个文件。refs 形如 ``source/path/to/a.json``。

        返回 ``{count, bytes, truncated, remaining, items}``；每项带
        ``text``（encoding="utf-8" 且可解码时）或 ``base64``，失败项带 ``error``。
        超过服务端单批上限会 ``truncated=true``，调用方按 ``remaining`` 拆批。
        """
        body: dict[str, Any] = {"items": list(refs)}
        if encoding:
            body["encoding"] = encoding
        return self._json("POST", self._url("batch"), json=body)

    def batch_text(self, refs: list[str], *, chunk: int = 200) -> dict[str, str]:
        """批量读文本，自动拆批 + 解码，返回 ``{ref: text}``；失败项不返回。"""
        out: dict[str, str] = {}
        pending = list(refs)
        while pending:
            part, pending = pending[:chunk], pending[chunk:]
            row = self.batch(part, encoding="utf-8")
            for item in row.get("items", []):
                ref = item.get("ref")
                if ref and "text" in item:
                    out[ref] = item["text"]
            # 服务端因字节上限截断时，把剩余项再拆一批继续
            if row.get("truncated") and not pending:
                done = {i.get("ref") for i in row.get("items", [])}
                rest = [r for r in part if r not in done]
                if rest:
                    for i in range(0, len(rest), max(1, chunk // 4)):
                        sub = rest[i:i + max(1, chunk // 4)]
                        for item in self.batch(sub, encoding="utf-8").get("items", []):
                            if item.get("ref") and "text" in item:
                                out[item["ref"]] = item["text"]
        return out

    def tree(self, root: str, path: str = "", *, depth: int = 2,
             limit: int = 200) -> dict[str, Any]:
        return self._json("GET", self._url("tree", root, path),
                          params={"depth": depth, "limit": limit})


def from_env() -> DataClient:
    """按 env 建客户端：DATA_API_URL + DATA_API_TOKEN。"""
    base = os.environ.get("DATA_API_URL", "").strip()
    if not base:
        raise RuntimeError("未配置 DATA_API_URL（例如 http://host:18090）")
    return DataClient(base, os.environ.get("DATA_API_TOKEN", ""))
