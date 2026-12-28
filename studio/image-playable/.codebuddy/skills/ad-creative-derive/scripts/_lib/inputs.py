"""多模态确定性输入解析：通用 .docx 文档解析 + hotspot-fetch 热点事件读取。

图片解析直接由主 Agent 调用平台原生 `vision_analyze` 完成；自然语言与商品信息
由主 Agent 整理后经 `save-brief` 落盘校验。本模块只处理需要确定性代码提取的
两类外部输入：
1. 任意 .docx 文档（纯标准库 zipfile + xml.etree，提取段落、表格与内嵌图片）
2. hotspot-fetch 产出的热点事件、可借势判定、类目映射与深度解析 insight
"""
from __future__ import annotations

import datetime as dt
import json
import os
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from store import CreativeError, E01, E02, E04, platform_root, read_json, register_asset, run_dir, write_json

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {"w": W_NS, "r": R_NS, "a": A_NS}

_MAX_TEXT_CHARS = 24000
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _xml_text(elem: ET.Element) -> str:
    return "".join(node.text or "" for node in elem.iter(f"{{{W_NS}}}t")).strip()


def _docx_rels(archive: zipfile.ZipFile) -> dict[str, str]:
    try:
        raw = archive.read("word/_rels/document.xml.rels")
    except KeyError:
        return {}
    root = ET.fromstring(raw)
    out: dict[str, str] = {}
    for rel in root:
        rid = rel.get("Id") or ""
        target = (rel.get("Target") or "").lstrip("/")
        if rid and target:
            out[rid] = target if target.startswith("word/") else f"word/{target}"
    return out


def parse_docx(run_id: str, file_path: str) -> dict[str, Any]:
    """解析任意 .docx 文档：抽出段落、表格与内嵌图片，并落盘到运行目录。"""
    src = Path(str(file_path or "").strip()).expanduser()
    if not src.is_file():
        raise CreativeError(E04, f"docx 文件不存在：{src}")
    if src.suffix.lower() != ".docx":
        raise CreativeError(E01, f"仅支持 .docx 文件，当前为：{src.suffix}")

    folder = run_dir(run_id)
    img_dir = folder / "inputs" / "docx_images"
    img_dir.mkdir(parents=True, exist_ok=True)

    paragraphs: list[str] = []
    tables: list[list[list[str]]] = []
    extracted_images: list[dict[str, Any]] = []

    try:
        with zipfile.ZipFile(src, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise CreativeError(E01, "docx 缺少 word/document.xml，文件可能损坏")
            doc_root = ET.fromstring(zf.read("word/document.xml"))
            rels = _docx_rels(zf)

            body = doc_root.find("w:body", NS)
            if body is not None:
                for child in body:
                    tag = child.tag.rsplit("}", 1)[-1]
                    if tag == "p":
                        text = _xml_text(child)
                        if text:
                            paragraphs.append(text)
                    elif tag == "tbl":
                        rows: list[list[str]] = []
                        for tr in child.findall("w:tr", NS):
                            cells = [_xml_text(tc) for tc in tr.findall("w:tc", NS)]
                            if any(cells):
                                rows.append(cells)
                        if rows:
                            tables.append(rows)

            # 提取内嵌图片（去重）
            seen_targets: set[str] = set()
            for blip in doc_root.iter(f"{{{A_NS}}}blip"):
                embed = blip.get(f"{{{R_NS}}}embed") or ""
                target = rels.get(embed, "")
                if not target or target in seen_targets or target not in zf.namelist():
                    continue
                seen_targets.add(target)
                ext = Path(target).suffix.lower()
                if ext not in _IMAGE_EXTS:
                    continue
                out_name = f"docx_{len(extracted_images) + 1:02d}{ext}"
                out_path = img_dir / out_name
                out_path.write_bytes(zf.read(target))
                asset = register_asset(run_id, path=out_path, kind="docx_image", label=out_name)
                extracted_images.append({
                    "name": out_name,
                    "path": str(out_path),
                    "asset_id": asset["asset_id"],
                    "url": asset["url"],
                })
    except zipfile.BadZipFile as exc:
        raise CreativeError(E01, f"无法打开 docx（不是有效 zip 包）：{src}") from exc

    full_text_parts = list(paragraphs)
    for idx, tbl in enumerate(tables, 1):
        full_text_parts.append(f"[表格 {idx}]")
        for row in tbl:
            full_text_parts.append(" | ".join(row))
    merged_text = "\n".join(full_text_parts)
    truncated = len(merged_text) > _MAX_TEXT_CHARS
    if truncated:
        merged_text = merged_text[:_MAX_TEXT_CHARS]

    result = {
        "source_file": str(src),
        "n_paragraphs": len(paragraphs),
        "n_tables": len(tables),
        "n_images": len(extracted_images),
        "truncated": truncated,
        "text": merged_text,
        "paragraphs": paragraphs[:200],
        "tables": tables[:20],
        "images": extracted_images,
    }
    write_json(folder / "inputs" / "docx_parsed.json", result)
    return result


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def _hotspot_db():
    """加载 hotspot-fetch 的 SQLite 访问层。

    **只有热点数据在本机且同级 skill 被一起部署时才有意义**。目标环境可能只装了
    本 skill（沙箱里没有兄弟目录），也可能是纯文件快照而没有 hotspot.db。这两种
    情况都不该让整个 parse-hotspot 以 E05 崩掉——调用点会捕获并退回文件/手工模式。
    """
    import importlib.util
    import sys

    cached = sys.modules.get("hotspot_db")
    if cached is not None and hasattr(cached, "connect_hotspot"):
        return cached
    path = Path(__file__).resolve().parents[3] / "hotspot-fetch" / "scripts" / "hotspot_db.py"
    if not path.is_file():
        raise CreativeError(
            E04,
            "未找到 hotspot-fetch 的 hotspot_db.py（同级 skill 未一并部署）。"
            "热点输入将退回文件快照与手工输入模式。",
        )
    spec = importlib.util.spec_from_file_location("hotspot_db", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["hotspot_db"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _optional_hotspot_db():
    """拿不到 hotspot_db 时返回 None，而不是抛错。"""
    try:
        return _hotspot_db()
    except Exception:  # noqa: BLE001
        return None


def _hotspot_root() -> Path:
    db = _optional_hotspot_db()
    if db is not None:
        try:
            return Path(db.resolve_root()).expanduser().resolve()
        except Exception:  # noqa: BLE001
            pass
    raw = (os.environ.get("DR_HOTSPOT_ROOT") or os.environ.get("DR_PLATFORM_ROOT") or "").strip()
    return Path(raw).expanduser().resolve() if raw else platform_root()


def _latest_hotspot_day(root: Path, requested_day: str = "") -> str:
    if requested_day:
        return requested_day.replace("-", "").strip()
    db = _optional_hotspot_db()
    if db is not None:
        try:
            latest = db.get_latest_hotspot_date(root=root)
            if latest:
                return latest
        except Exception:  # noqa: BLE001
            pass
    daily_dir = root / "hotspot_daily"
    if daily_dir.is_dir():
        days = sorted([p.name for p in daily_dir.iterdir() if p.is_dir() and p.name.isdigit()], reverse=True)
        if days:
            return days[0]
    return dt.datetime.now().strftime("%Y%m%d")


def parse_hotspot(
    run_id: str,
    *,
    event_id: str = "",
    insight_id: str = "",
    day: str = "",
    category_key: str = "",
    manual: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """读取热点事件、合规判定、类目映射与深度解析。

    三级降级，任何一级成功都不再往下：
    1. **SQLite**（hotspot-fetch 的 hotspot.db，本机部署了上游 skill 时）
    2. **文件快照**（`hotspot_daily/<day>/events.jsonl` 等旧格式）
    3. **手工输入**（`manual`：目标环境缺少上游 skill 或事实检索不可用时，
       由主 Agent 把用户给的事件与摘要如实带进来；此时 anchors 为空，
       方案里不得把未核实的事实写成广告背书）

    上游缺失不是错误——只有「三样都没有」才报 E04。
    """
    if not event_id and not insight_id and not manual:
        raise CreativeError(
            E01,
            "parse-hotspot 需要提供 event_id、insight_id 或 manual（手工输入的热点信息）之一",
        )

    root = _hotspot_root()
    db = _optional_hotspot_db()
    folder = run_dir(run_id)
    insight: dict[str, Any] = {}
    warnings: list[str] = []

    if insight_id:
        if db is not None:
            try:
                insight = db.get_insight(insight_id, root=root) or {}
            except Exception:  # noqa: BLE001
                insight = {}
        if not insight:
            insight = read_json(root / "insight" / f"{insight_id}.json", {}) or {}
        if not insight:
            raise CreativeError(E04, f"热点解析记录不存在：{insight_id}")
        event_id = event_id or str(insight.get("event_id") or "")
        category_key = category_key or str(insight.get("category_key") or "")

    resolved_day = _latest_hotspot_day(root, day)
    event: dict[str, Any] = {}
    verdict: dict[str, Any] = {}
    mapped_categories: list[dict[str, Any]] = []

    if event_id:
        if db is not None:
            try:
                db_events = {str(r.get("event_id")): r for r in db.get_events(resolved_day, root=root)}
                db_analyses = {str(r.get("event_id")): r for r in db.get_analysis(resolved_day, root=root)}
                db_maps = {str(r.get("event_id")): r for r in db.get_mappings(resolved_day, root=root)}
                if db_events:
                    event = db_events.get(event_id, {})
                    verdict = db_analyses.get(event_id, {})
                    mapped_categories = list((db_maps.get(event_id) or {}).get("matches") or [])
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"hotspot.db 读取失败，已退回文件快照：{type(exc).__name__}")
        if not event:
            day_dir = root / "hotspot_daily" / resolved_day
            if day_dir.is_dir():
                events = {str(r.get("event_id")): r for r in _read_jsonl(day_dir / "events.jsonl")}
                analyses = {str(r.get("event_id")): r for r in _read_jsonl(day_dir / "analysis.jsonl")}
                maps = {str(r.get("event_id")): r for r in _read_jsonl(day_dir / "category_map.jsonl")}
                event = events.get(event_id, {})
                verdict = analyses.get(event_id, {})
                mapped_categories = list((maps.get(event_id) or {}).get("matches") or [])

    # 兜底：上游没有这条事件时，用主 Agent 手工带进来的信息继续，并如实标注来源
    manual = manual or {}
    manual_used = False
    if not event and not insight and manual:
        manual_used = True
        if not warnings:
            warnings.append("未从 hotspot-fetch 取到该事件，已按手工输入的热点信息继续（事实未核实）")
    if not event and not insight and not manual_used:
        raise CreativeError(
            E04,
            f"未找到热点事件 {event_id}（日期：{resolved_day}）。"
            "请先运行 hotspot-fetch 获取当日热点，或用 manual 参数直接带上事件标题与摘要。",
            {"hint": "manual 形如 {\"title\":\"...\",\"summary\":\"...\"}；缺失上游时它不会让流程中断"},
        )

    # 合规硬护栏：如果 hotspot-fetch 明确判定不可借势，拒绝继续
    if verdict and verdict.get("borrowable") is False:
        raise CreativeError(
            E02,
            f"热点事件 {event_id} 已被判定为不可借势，禁止用于广告创作",
            {"block_reasons": verdict.get("block_reasons") or []},
        )

    # 若还没拿到 insight，尝试在 SQLite 或旧 insight 目录按 event_id + category_key 查找已有解析
    if not insight and event_id and db is not None:
        try:
            found = db.find_insight_by_event(event_id, category_key, root=root)
            if found:
                insight_id, insight = found
        except Exception:  # noqa: BLE001
            pass
    if not insight and event_id and (root / "insight").is_dir():
        for fp in sorted((root / "insight").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            row = read_json(fp, {}) or {}
            if str(row.get("event_id") or "") == event_id:
                if not category_key or str(row.get("category_key") or "") == category_key:
                    insight = row
                    insight_id = fp.stem
                    break

    anchors: list[dict[str, Any]] = []
    for f in (insight.get("facts") or [])[:12]:
        if isinstance(f, dict) and f.get("id"):
            anchors.append({"id": str(f["id"]), "kind": "fact", "text": str(f.get("text") or "")})
    for s in (insight.get("symbols") or [])[:8]:
        if isinstance(s, dict) and s.get("id"):
            anchors.append({
                "id": str(s["id"]),
                "kind": "symbol",
                "text": str(s.get("text") or ""),
                "meaning": str(s.get("meaning") or ""),
            })

    result = {
        "event_id": event_id,
        "insight_id": insight_id,
        "day": resolved_day,
        "title": (insight.get("event") or {}).get("title") or event.get("title") or str(manual.get("title") or ""),
        "summary": (
            event.get("summary")
            or (insight.get("event") or {}).get("summary")
            or str(manual.get("summary") or "")
        ),
        "borrowable": verdict.get("borrowable", True),
        "risk_notes": verdict.get("risk_notes") or verdict.get("block_reasons") or [],
        "category_key": category_key or str(insight.get("category_key") or "") or str(manual.get("category_key") or ""),
        "mapped_categories": [
            {"category_key": m.get("category_key"), "reason": m.get("reason")}
            for m in mapped_categories[:10]
            if isinstance(m, dict)
        ],
        # 事实来源透明度：下游据此决定「能不能把事实写成广告背书」
        "source": "manual" if manual_used else ("insight" if insight else "hotspot_fetch"),
        "facts_verified": bool(insight.get("facts")),
        "has_deep_insight": bool(insight),
        "anchors": anchors,
        "mechanisms": insight.get("mechanisms") or [],
        "time_stage": insight.get("time_stage") or {},
        "attribution_links": insight.get("attribution_links") or [],
        "warnings": warnings,
        # 手工模式下把用户原话带下去，避免 Agent 凭记忆复述
        "manual": dict(manual) if manual_used else {},
    }
    write_json(folder / "inputs" / "hotspot_parsed.json", result)
    return result
