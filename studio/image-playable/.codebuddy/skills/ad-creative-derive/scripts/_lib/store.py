"""运行存储、状态进度、资产登记与统一错误码。

运行目录布局::

    <DR_PLATFORM_ROOT>/creative_derive/runs/<run_id>/
        state.json            当前阶段、进度百分比、计数器（供前端轮询）
        brief.json            Step 1-2 解析后的统一 CreativeBrief
        references.json       Step 3 检索到的参考簇骨架（或 from_zero）
        plan.json             Step 4 创意方案（单套多方案 / 批量方案表）
        plan.html             可视化方案对比/确认卡片
        templates/<id>.json   Step 5 对齐爆款库同构 struct + 确定性 prompt
        images/<id>/          Step 6 生图成品与 2277 九图切分单图
        reviews.json          Step 6 五维质检结果
        assets.json           已登记资产白名单（供 /api/creative/runs/<id>/assets/<aid> 读取）
        export/               最终交付物（clustered.json 或 manifest.json）
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

SKILL_NAME = "ad-creative-derive"

# 统一错误码（前端与 Agent 据此区分「改输入」与「重试」）
E01 = "E01"  # 参数不合规 / 校验未通过
E02 = "E02"  # 权限或策略阻断（如事件不可借势）
E03 = "E03"  # 数据样本不足
E04 = "E04"  # 上游文件/运行记录缺失
E05 = "E05"  # 外部或运行时异常

#: run_id 格式：crYYYYMMDD-8位十六进制（前端进度轮询以此正则识别）
RUN_ID_RE = re.compile(r"^cr\d{8}-[0-9a-f]{8}$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")

# 6 步工作流阶段编号（固定 1..6，对应前端进度条）
STAGE_MAP: dict[str, tuple[int, str]] = {
    "init": (1, "输入适配"),
    "parse": (2, "输入解析"),
    "retrieve": (3, "参考模板检索"),
    "plan": (4, "创意方案"),
    "template": (5, "模板定稿"),
    "render": (6, "生图与交付"),
}


class CreativeError(RuntimeError):
    """结构化业务异常，入口自动转为 JSON 失败体。"""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "message": self.message, "detail": self.detail}


def utc_now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_text(raw)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def platform_root() -> Path:
    raw = (
        os.environ.get("DR_PLATFORM_ROOT")
        or os.environ.get("DR_CREATIVE_ROOT")
        or os.environ.get("DR_HOTSPOT_ROOT")
        or ""
    ).strip()
    if raw:
        return Path(raw).expanduser().resolve()
    data_root = (os.environ.get("ADCREATIVEBUDDY_DATA_ROOT") or "").strip()
    if data_root:
        return (Path(data_root).expanduser().resolve() / "platform")
    return (Path.cwd() / "var" / "platform").resolve()


def runs_root() -> Path:
    root = platform_root() / "creative_derive" / "runs"
    root.mkdir(parents=True, exist_ok=True)
    return root


def validate_id(value: str, what: str = "id") -> str:
    text = str(value or "").strip()
    if not SAFE_ID_RE.match(text):
        raise CreativeError(E01, f"非法 {what}: {value!r}")
    return text


def new_run_id() -> str:
    day = dt.datetime.now().strftime("%Y%m%d")
    return f"cr{day}-{uuid.uuid4().hex[:8]}"


def run_dir(run_id: str, *, create: bool = False) -> Path:
    safe = validate_id(run_id, "run_id")
    folder = runs_root() / safe
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    elif not folder.is_dir():
        raise CreativeError(E04, f"运行记录不存在：{safe}")
    return folder


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def emit_event(
    *,
    stage_key: str,
    title: str,
    status: str = "start",
    percent: float | None = None,
    detail: str = "",
    run_id: str = "",
) -> None:
    """向 stdout 输出单行 @@EVENT 标记，宿主会转成前端 skill_stage 进度卡片。"""
    stage_num, stage_name = STAGE_MAP.get(stage_key, (1, stage_key))
    payload: dict[str, Any] = {
        "type": "skill_stage",
        "skill": SKILL_NAME,
        "stage": stage_num,
        "total": len(STAGE_MAP),
        "title": title or stage_name,
        "status": status,
        "detail": detail,
    }
    if percent is not None:
        payload["percent"] = round(max(0.0, min(100.0, float(percent))), 1)
    if run_id:
        payload["run_id"] = run_id
    print("@@EVENT " + json.dumps(payload, ensure_ascii=False), flush=True)


def load_state(run_id: str) -> dict[str, Any]:
    folder = run_dir(run_id)
    state = read_json(folder / "state.json", {})
    if not isinstance(state, dict) or not state:
        raise CreativeError(E04, f"运行状态缺失：{run_id}")
    return state


def save_state(run_id: str, state: dict[str, Any]) -> dict[str, Any]:
    folder = run_dir(run_id, create=True)
    state["updated_at"] = utc_now()
    write_json(folder / "state.json", state)
    return state


def update_progress(
    run_id: str,
    *,
    stage_key: str,
    stage_label: str,
    percent: float | None = None,
    total_items: int | None = None,
    done_items: int | None = None,
    failed_items: int | None = None,
    finished: bool | None = None,
    emit: bool = True,
    detail: str = "",
) -> dict[str, Any]:
    """同步更新 state.json 并按需推送 @@EVENT，使轮询与实时事件保持一致。"""
    state = load_state(run_id)
    state["stage"] = stage_key
    state["stage_label"] = stage_label
    if total_items is not None:
        state["total"] = max(0, int(total_items))
    if done_items is not None:
        state["done"] = max(0, int(done_items))
    if failed_items is not None:
        state["failed"] = max(0, int(failed_items))
    if percent is not None:
        state["percent"] = round(max(0.0, min(100.0, float(percent))), 1)
    elif state.get("total", 0) > 0:
        completed = int(state.get("done", 0)) + int(state.get("failed", 0))
        state["percent"] = round(min(100.0, completed * 100.0 / int(state["total"])), 1)
    if finished is not None:
        state["finished"] = bool(finished)
    save_state(run_id, state)
    if emit:
        status = "done" if state.get("finished") else "start"
        emit_event(
            stage_key=stage_key,
            title=stage_label,
            status=status,
            percent=state.get("percent"),
            detail=detail or stage_label,
            run_id=run_id,
        )
    return state


def register_asset(
    run_id: str,
    *,
    path: Path,
    kind: str,
    item_id: str = "",
    label: str = "",
) -> dict[str, Any]:
    """登记运行目录内的产物到 assets.json，返回可供前端直读的 URL。"""
    folder = run_dir(run_id)
    resolved = path.resolve()
    try:
        resolved.relative_to(folder.resolve())
    except ValueError as exc:
        raise CreativeError(E01, f"资产路径超出运行目录：{path}") from exc
    if not resolved.is_file():
        raise CreativeError(E04, f"资产文件不存在：{path}")

    assets_path = folder / "assets.json"
    assets = read_json(assets_path, {})
    if not isinstance(assets, dict):
        assets = {}
    digest = sha256_file(resolved)
    asset_id = f"a_{sha256_text(f'{run_id}|{resolved.relative_to(folder.resolve())}|{kind}')[:16]}"
    record = {
        "asset_id": asset_id,
        "kind": kind,
        "item_id": item_id,
        "label": label or resolved.name,
        "path": str(resolved),
        "rel_path": str(resolved.relative_to(folder.resolve())),
        "sha256": digest,
        "bytes": resolved.stat().st_size,
        "url": f"/api/creative/runs/{run_id}/assets/{asset_id}",
        "created_at": utc_now(),
    }
    assets[asset_id] = record
    write_json(assets_path, assets)
    return record
