"""统一爆款库数据通道：本地目录直读优先，跨主机时回退 DATA_API_URL。

与宿主环境的约定：
- 本地直读顺序：DR_DATA_SOURCE_ROOT -> DR_MIRROR_ROOT（包含 04_hot_library 目录即可）
- 远程回退：DATA_API_URL + DATA_API_TOKEN（按需拉取指针与目标基线，无需整库同步）
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from store import CreativeError, E04

FORMS = (2277, 311, 711, 712)


def _env(*keys: str) -> str:
    for key in keys:
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    return ""


class DataLink:
    """直读本地爆款库，缺失时按需走轻量 DATA_API_URL。"""

    def __init__(self, *, cache_root: Path | None = None) -> None:
        self.source = Path(_env("DR_DATA_SOURCE_ROOT")).expanduser() if _env("DR_DATA_SOURCE_ROOT") else None
        self.mirror = Path(_env("DR_MIRROR_ROOT")).expanduser() if _env("DR_MIRROR_ROOT") else None
        self.api_url = _env("DATA_API_URL").rstrip("/")
        self.api_token = _env("DATA_API_TOKEN")
        self.api_root = _env("DATA_API_ROOT_NAME") or "source"
        default_cache = Path(_env("DR_PLATFORM_ROOT") or "/tmp/dr_platform") / "data_cache"
        self.cache = cache_root or default_cache

    def local_root(self) -> Path | None:
        for candidate in (self.source, self.mirror):
            if candidate and (candidate / "04_hot_library").is_dir():
                return candidate
        return None

    def mode(self) -> str:
        if self.local_root() is not None:
            return "local"
        if self.api_url:
            return "api"
        return "none"

    def _api_get_json(self, rel: str) -> dict[str, Any]:
        if not self.api_url:
            raise CreativeError(
                E04,
                "爆款库通道未配置（未发现本地 DR_DATA_SOURCE_ROOT/DR_MIRROR_ROOT，也未配置 DATA_API_URL）。"
                "若无需参考爆款库，可在 retrieve 时传 skip_reference=true 走中性骨架。",
            )
        import urllib.request

        url = f"{self.api_url}/api/data/get/{self.api_root}/{rel.lstrip('/')}"
        headers = {"X-Data-Token": self.api_token} if self.api_token else {}
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise CreativeError(E04, f"数据接口读取失败（{rel}）：{type(exc).__name__}: {exc}") from exc

    def library_pointer(self, form: int) -> dict[str, Any]:
        rel = f"04_hot_library/{int(form)}/current"
        root = self.local_root()
        if root is not None:
            fp = root / rel
            if fp.is_file():
                try:
                    return json.loads(fp.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise CreativeError(E04, f"爆款库指针损坏：{fp}: {exc}") from exc
            raise CreativeError(E04, f"形态 {form} 缺少爆款库指针：{fp}")
        return self._api_get_json(rel)

    def library_file(self, form: int) -> tuple[Path, str]:
        """返回 (clustered.json 路径, base_date)。仅本地直读模式返回文件路径。"""
        pointer = self.library_pointer(form)
        base_date = str(pointer.get("base_date") or "").strip()
        if not base_date:
            raise CreativeError(E04, f"形态 {form} 的 current 指针缺少 base_date")
        root = self.local_root()
        if root is not None:
            target = root / "04_hot_library" / str(int(form)) / "base" / base_date / "clustered.json"
            if not target.is_file():
                raise CreativeError(E04, f"爆款库基线不存在：{target}")
            return target, base_date
        # API 模式缓存到本地 data_cache
        cached = self.cache / "04_hot_library" / str(int(form)) / "base" / base_date / "clustered.json"
        if not cached.is_file():
            cached.parent.mkdir(parents=True, exist_ok=True)
            data = self._api_get_json(f"04_hot_library/{int(form)}/base/{base_date}/clustered.json")
            tmp = cached.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, cached)
        return cached, base_date

    def probe(self) -> dict[str, Any]:
        root = self.local_root()
        forms_info: dict[str, Any] = {}
        for form in FORMS:
            try:
                ptr = self.library_pointer(form)
                base_date = str(ptr.get("base_date") or "")
                forms_info[str(form)] = {"ok": bool(base_date), "base_date": base_date}
            except CreativeError as exc:
                forms_info[str(form)] = {"ok": False, "error": exc.message}
        return {
            "mode": self.mode(),
            "local_root": str(root) if root else "",
            "api_url": self.api_url if not root else "",
            "forms": forms_info,
        }
