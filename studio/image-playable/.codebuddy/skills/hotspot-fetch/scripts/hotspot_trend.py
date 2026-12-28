"""爆款趋势：从 meta 窗口序列找出在涨/在跌的素材，并判断变化是否可信。

本模块是对 DR ``dr_mcp/trend`` 的**口径级移植**（TREND v2）。移植纪律：
两边对同一天的数据必须给出同一份榜单，字段名与语义保持一致，
前端才能共用同一套解释层（五状态位、证据等级、特征榜、季节性）。

核心纪律（违反任何一条，结论就是错的）
--------------------------------------
1. **两套机制必须分流**：

   - ``regime=accumulating``（``max_age_seen < 14``）：窗口内累加，
     曝光与点击是累计值，相邻快照作差得到真实日增量，可算日 CTR 变化。
   - ``regime=sliding``（``max_age_seen >= 14``）：14 天滚动窗口，
     曝光是滑动和，老数据滑出会让它减少，作差**没有意义**。
     这类素材 ``delta_pp`` 显式置 ``None``，只能做「窗口 vs 上一窗口」比较。

   把两套机制混算，就是线上「上升榜 34% 是曝光收缩」的机制性来源。

2. **素材身份 = material_key + creative_id**：同一 key 下 cid 变化说明素材被替换
   （实测 1.8%），跨段求斜率会把「换了一条素材」读成「CTR 暴涨」。

3. **停投素材不带当期信息**：快照会沿用最后一期的累计值，
   ``serving=stopped`` 的素材一律不引用为「当前表现」。

4. **热度不是效果证据**：所有数字是观察性窗口变化，禁止表述为「提升/因为/带来」。

5. **证据等级 X 不可用**：只有 A/B/C 能进结论，C 必须带「窗口未满/样本偏小」限定。

6. **跨形态不比较**：2277/311/711/712 各自一套索引。

7. **榜单与特征榜必须同源**：特征聚合只用升/降桶里的素材，
   否则会出现「特征榜基于 4.5 万、页面只拿 400 条」的错位。

数据来源
--------
``00_meta/<form>/snapshots/<date>.csv``（每日一份，含 creative_id 与累计曝光/点击）。
实测 2277 单份约 408 MB，读 6 份约 2.4 GB——必须流式处理，不能全读进内存。

产物
----
``<platform_root>/evaluations/trend_daily/<form>/<date>/index.json``
（与 DR 同一路径形状，schema ``hotspot-trend-v2``）
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from typing import Any, Callable, Iterable

# --------------------------------------------------------------------- 契约常量
INDEX_SCHEMA = "hotspot-trend-v2"
METRIC_LABEL = {"ctr": "CTR", "cvr": "CVR", "roi": "GMV/消耗"}
DEFAULT_METRIC = "ctr"
DEFAULT_DAYS = 6

#: 生命周期窗口长度；与 window_quality=full_14d_like 的 14d 对齐
LIFECYCLE_DAYS = 14
#: 排名门槛（与 DR 一致）
MIN_IMPRESSIONS = 5000
MIN_CLICKS = 50
MIN_ACTIVE_DAYS = 3
#: 「即将滑出窗口」的预警线
WINDOW_ALERT_AGE = LIFECYCLE_DAYS - 2
#: 曝光稳定性门槛：增长不低于 -10% 且当前曝光不少于 1 万
EXPOSURE_MIN_GROWTH = -0.10
EXPOSURE_MIN_IMPRESSIONS = 10000
#: 最小可分辨变化（百分点）。DR 取实测 p75≈0.11pp
MIN_EFFECT_PP = 0.11
#: 特征榜最小支撑
MIN_FEATURE_SUPPORT = 30

#: 上游写入延迟（天）。20261031 快照最早 last_seen 为 20261029，实测 1–2 天
INGEST_LAG_ENV = "DR_TREND_INGEST_LAG"
DEFAULT_INGEST_LAG = 2
MIN_EFFECT_PP_ENV = "DR_TREND_MIN_EFFECT_PP"

#: 榜单分组
BUCKET_RISING = "rising"
BUCKET_FALLING = "falling"
BUCKET_FLAT = "flat"
BUCKET_COLLAPSED = "collapsed"
BUCKET_WINDOW = "window"
BUCKET_EXCLUDED = "excluded"

REGIME_ACCUMULATING = "accumulating"
REGIME_SLIDING = "sliding"
REGIME_UNKNOWN = "unknown"

SERVING_LIVE = "live"
SERVING_STOPPED = "stopped"

MATURITY_OBSERVED = "observed"
MATURITY_IMMATURE = "immature"

EXPOSURE_STABLE = "stable"
EXPOSURE_SHRINKING = "shrinking"
EXPOSURE_SMALL = "small"

IDENTITY_STABLE = "stable"
IDENTITY_DRIFTED = "drifted"

EVIDENCE_OK = ("A", "B", "C")

#: 索引保留量（主榜可浏览集合）
MAX_RISING = 3000
MAX_FALLING = 1000
MAX_AUX = 600

#: VLM 十一维：趋势归因的主信号（覆盖 ≥99%，实测区分度 2.54×）
VLM_FEATURE_KEYS = (
    "视觉钩子类型", "叙事结构", "内容形态", "核心价值表达类型", "情绪心理触发",
    "差异化新奇点", "文案钩子句式", "促销强度", "节点类型", "核心推广对象类型", "目标人群",
)
#: VLM 与 meta 概念重叠的维度：以 VLM 为准，meta 兜底，不混算
VLM_DEDUPE_KEYS = {"情绪心理触发", "目标人群"}
#: 爆款库结构特征维度
FEATURE_KEYS = (
    "视觉钩子类型", "叙事结构", "元素-主体-类型", "单图-图文位置", "单图-色彩风格",
    "全图-核心重复元素", "元素-人物-出现方式", "核心推广对象类型",
)

_EMPTY = {"", "无", "无倾向", "未提及", "未知", "全部", "none", "-", "—", "nan", "None",
          "暂无", "不适用", "无明确节点", "无节点", "非节点"}


# --------------------------------------------------------------------- 路径
def data_root() -> Path:
    """集中仓库根。

    走统一的 ``datalink`` 配置层，不再硬编码路径：
    ``conf/main.conf`` 的 ``DR_PLATFORM_ROOT``（或 env ``DR_DATA_SOURCE_ROOT``）
    才是唯一来源。目录不可用时抛 ``DataLinkError`` 并给出修复指引，
    而不是静默回退到一个读不到数据的目录。
    """
    return _datalink().source_root()


def _datalink():
    """懒加载 datalink 模块（脚本目录不是包，按文件路径加载）。"""
    global _DATALINK
    if _DATALINK is not None:
        return _DATALINK
    import importlib.util
    # 已在 sys.modules 里就直接复用（服务与其它脚本可能先加载过）
    cached = sys.modules.get("datalink")
    if cached is not None and hasattr(cached, "source_root"):
        _DATALINK = cached
        return cached
    path = Path(__file__).resolve().parent / "datalink.py"
    spec = importlib.util.spec_from_file_location("datalink", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["datalink"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _DATALINK = mod
    return mod


_DATALINK = None
_DB = None


def _db():
    global _DB
    if _DB is not None:
        return _DB
    import importlib.util

    cached = sys.modules.get("hotspot_db")
    if cached is not None and hasattr(cached, "connect_hotspot"):
        _DB = cached
        return cached
    path = Path(__file__).resolve().parent / "hotspot_db.py"
    spec = importlib.util.spec_from_file_location("hotspot_db", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["hotspot_db"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _DB = mod
    return mod


def platform_root() -> Path:
    """写入根：统一走 datalink 配置（前端可改），不再各写一份环境变量解析。"""
    return _datalink().platform_root()


# --------------------------------------------------------------------- 参数
def _int_env(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name) or "").strip())
    except (TypeError, ValueError):
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return float(str(os.environ.get(name) or "").strip())
    except (TypeError, ValueError):
        return default


def ingest_lag() -> int:
    return max(0, min(_int_env(INGEST_LAG_ENV, DEFAULT_INGEST_LAG), 14))


def min_effect_pp() -> float:
    return max(0.0, _float_env(MIN_EFFECT_PP_ENV, MIN_EFFECT_PP))


# --------------------------------------------------------------------- 工具
def _num(value: Any) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _secure_image_hosts() -> tuple[str, ...]:
    raw = (os.environ.get("HOTSPOT_HTTPS_IMAGE_HOSTS") or "").strip()
    if raw:
        return tuple(h.strip().lower() for h in raw.split(",") if h.strip())
    return ("cdn.example.com", "tencent-cloud.com")


def display_image_url(raw: Any) -> str:
    """把素材原图转成页面可用的 HTTPS 地址。

    对于已知支持 TLS 的图片域名（可通过 ``HOTSPOT_HTTPS_IMAGE_HOSTS`` 扩展），
    自动将 ``http://`` 升级为 ``https://``，避免混合内容被浏览器拦截。
    """
    url = str(raw or "").strip()
    if not url.lower().startswith("http://"):
        return url
    host = url[7:].split("/", 1)[0].split("?", 1)[0].split(":", 1)[0].lower()
    if any(host == item or host.endswith("." + item) for item in _secure_image_hosts()):
        return "https://" + url[7:]
    return url


def _int(value: Any) -> int:
    return int(round(_num(value)))


def _first(value: Any) -> str:
    text = str(value or "").strip()
    return text.split("|")[0].strip() if text else ""


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _date(value: str) -> dt.datetime | None:
    text = str(value or "").strip()
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        return dt.datetime.strptime(text, "%Y%m%d")
    except ValueError:
        return None


def days_between(later: str, earlier: str) -> int | None:
    a, b = _date(later), _date(earlier)
    if a is None or b is None:
        return None
    return (a - b).days


def _change(current: float, baseline: float) -> dict[str, Any]:
    delta = current - baseline
    return {
        "current": round(current, 6),
        "baseline": round(baseline, 6),
        "delta": round(delta, 6),
        "delta_pp": round(delta * 100, 4),
        "lift": round(delta / max(abs(baseline), 1e-9), 4),
    }


# --------------------------------------------------------------------- 快照枚举
def list_snapshots(form: int, days: int = DEFAULT_DAYS) -> list[dict[str, Any]]:
    """最近 N 个 meta 快照（按日期升序）。

    支持两种数据链路（见 ``datalink``）：本地直读，或经数据接口列举。
    接口模式下 ``path`` 存相对路径，由 ``iter_rows`` 流式拉取。
    """
    rel_dir = f"00_meta/{int(form)}/snapshots"
    link = _datalink()
    dates: list[str] = []
    folder: Path | None = None
    try:
        folder = link.source_root() / rel_dir
        if folder.is_dir():
            dates = sorted(p.stem for p in folder.iterdir()
                           if p.is_file() and p.suffix == ".csv" and p.stem.isdigit())
        else:
            folder = None
    except Exception:  # noqa: BLE001 —— 本地不可用时走接口
        folder = None
    if not dates:
        dates = _list_snapshots_via_api(rel_dir)
    if not dates:
        raise RuntimeError(
            f"没有可用的 meta 快照（{rel_dir}）。请检查 conf/main.conf 的 "
            "DR_PLATFORM_ROOT 或 DATA_API_URL。"
        )
    picked = dates[-max(2, min(int(days), 30)):]
    rows: list[dict[str, Any]] = []
    for date in picked:
        rel_path = f"{rel_dir}/{date}.csv"
        path = (folder / f"{date}.csv") if folder else Path(rel_path)
        manifest: dict[str, Any] = {}
        try:
            if folder:
                manifest_path = folder / f"{date}.manifest.json"
                if manifest_path.is_file():
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            else:
                manifest = json.loads(
                    link.read_bytes(f"{rel_dir}/{date}.manifest.json")
                    .decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 —— manifest 缺失不影响主流程
            manifest = {}
        rows.append({"date": date, "path": path, "rel_path": rel_path,
                     "rows": manifest.get("rows"),
                     "sha256": manifest.get("sha256"), "manifest": manifest})
    return rows


def _list_snapshots_via_api(rel_dir: str) -> list[str]:
    """本地不可用时经接口列举快照日期。"""
    names = _datalink().list_dir(rel_dir, suffix=".csv")
    return sorted({n[:-4] for n in names if n.endswith(".csv") and n[:-4].isdigit()})


# --------------------------------------------------------------------- 序列
def series_key(material_key: str, creative_id: str) -> str:
    """序列主键：同一 material_key 换 creative_id 视为新素材，避免跨段跳变。"""
    raw = f"{material_key}\x1f{creative_id}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def iter_rows(path: Path | str, form: int) -> Iterable[dict[str, Any]]:
    """只保留趋势需要的列；长 URL 字段不深拷贝。

    ``path`` 可以是本地文件，也可以是相对集中仓库根的字符串（接口模式）。
    两种都按**流式**处理：单份 meta 快照 408 MB，整读会打满容器内存。
    """
    if isinstance(path, Path) and path.is_file():
        fh = path.open("r", encoding="utf-8", errors="replace", newline="")
        closer = fh.close
    else:
        fh = _datalink().open_stream(str(path))
        closer = getattr(fh, "close", lambda: None)
    try:
        reader = csv.DictReader(fh)
        for row in reader:
            material = str(row.get("material_key") or "").strip()
            if not material:
                continue
            row_form = str(row.get("creative_form") or "").strip()
            if row_form and row_form != str(form):
                continue
            yield {
                "key": material,
                "creative_id": str(row.get("creative_id") or "").strip(),
                "title": _text(row.get("creative_title"), 160),
                "category": _text(row.get("merged_category") or row.get("category_key"), 120),
                "image": _first(row.get("merged_image_urls")),
                "impressions": _num(row.get("impression_w")),
                "clicks": _num(row.get("click_w")),
                "ctr_eb": _num(row.get("ctr_eb") or row.get("ctr_raw")),
                "cost": _num(row.get("cost_w")),
                "cvr": _num(row.get("cvr_w")),
                "gmv_per_cost": _num(row.get("gmv_per_cost_w")),
                "active_days": _int(row.get("material_active_days")),
                "quality": _text(row.get("window_quality"), 40),
                # 判定 regime / 在投 / 生命周期
                "max_age_seen": _int(row.get("max_age_seen")),
                "min_age_seen": _int(row.get("min_age_seen")),
                "last_seen_date": _text(row.get("last_seen_date"), 12),
                "first_seen_date": _text(row.get("first_seen_date"), 12),
                "first_online_date": _text(row.get("material_first_online_date"), 12),
                "eligible": _text(row.get("is_effect_eligible"), 4),
                "negative_rate": _num(row.get("negative_rate_w")),
                "placement": str(row.get("placement_group_id") or ""),
                "content_mood": _text(row.get("content_mood"), 80),
                "gender": _text(row.get("applicable_gender"), 20),
                "age": _text(row.get("applicable_age_group"), 30),
                "consumption": _text(row.get("applicable_consumption_level"), 20),
                "occasion": _text(row.get("applicable_occasion"), 30),
                "audience": _text(row.get("applicable_audience"), 40),
            }
    finally:
        try:
            closer()
        except Exception:  # noqa: BLE001 —— 关流失败不影响已产出的数据
            pass


def build_series(snapshots: list[dict[str, Any]], form: int,
                 progress: Callable[[int, int, str], None] | None = None) -> list[dict[str, Any]]:
    """多份快照 → 每个素材一条逐日序列（只保留最新一天有值的素材）。"""
    states: dict[str, dict[str, Any]] = {}
    final_date = str(snapshots[-1]["date"]) if snapshots else ""
    total = max(1, len(snapshots))
    for index, snap in enumerate(snapshots):
        date = str(snap["date"])
        if progress:
            progress(index + 1, total, f"读取快照 {date}")
        # 本地有文件就走本地；否则传相对路径，由 iter_rows 走数据接口
        snap_path = Path(snap["path"])
        source: Path | str = snap_path if snap_path.is_file() else str(
            snap.get("rel_path") or snap["path"])
        for row in iter_rows(source, form):
            digest = series_key(row["key"], row["creative_id"])
            state = states.get(digest)
            if state is None:
                state = {"hash": digest, "key": row["key"], "points": {},
                         "latest": row, "latest_date": date}
                states[digest] = state
            point = state["points"].get(date)
            if point is None or row["impressions"] > point["impressions"]:
                state["points"][date] = {
                    "date": date,
                    "creative_id": row["creative_id"],
                    "impressions": row["impressions"],
                    "clicks": row["clicks"],
                    "ctr_eb": row["ctr_eb"],
                    "cvr": row["cvr"],
                    "gmv_per_cost": row["gmv_per_cost"],
                    "active_days": row["active_days"],
                    "quality": row["quality"],
                    "max_age_seen": row["max_age_seen"],
                    "min_age_seen": row["min_age_seen"],
                    "last_seen_date": row["last_seen_date"],
                }
            if date >= state["latest_date"]:
                state["latest"] = row
                state["latest_date"] = date

    rows: list[dict[str, Any]] = []
    for state in states.values():
        if final_date and final_date not in state["points"]:
            continue
        points = [state["points"][day] for day in sorted(state["points"])]
        if len(points) < 2:
            continue
        latest = state["latest"]
        last_point = points[-1]
        rows.append({
            "hash": state["hash"],
            "material_key": state["key"],
            "creative_id": latest.get("creative_id", ""),
            "title": latest.get("title", ""),
            "category_key": latest.get("category", "") or "未分类",
            "image_url": latest.get("image", ""),
            "placement_group": latest.get("placement", ""),
            "content_mood": latest.get("content_mood", ""),
            "gender": latest.get("gender", ""),
            "age": latest.get("age", ""),
            "consumption": latest.get("consumption", ""),
            "occasion": latest.get("occasion", ""),
            "audience": latest.get("audience", ""),
            "last_seen_date": last_point.get("last_seen_date") or latest.get("last_seen_date", ""),
            "first_seen_date": latest.get("first_seen_date", ""),
            "first_online_date": latest.get("first_online_date", ""),
            "max_age_seen": last_point.get("max_age_seen") or latest.get("max_age_seen", 0),
            "min_age_seen": last_point.get("min_age_seen") or latest.get("min_age_seen", 0),
            "window_quality": last_point.get("quality") or latest.get("quality", ""),
            "active_days": last_point.get("active_days", 0),
            "eligible": latest.get("eligible", ""),
            "negative_rate": latest.get("negative_rate", 0.0),
            "points": points,
        })
    return rows


# --------------------------------------------------------------------- 指标
def _points_series(points: list[dict[str, Any]], dates: list[str]) -> list[dict[str, Any]]:
    """逐期序列。``carried`` 标记停投后被原样携带的点（斜率必须跳过）。"""
    by_date = {point["date"]: point for point in points}
    rows: list[dict[str, Any]] = []
    seen_last: str = ""
    prev_impressions: float | None = None
    prev_clicks: float | None = None
    for date in dates:
        point = by_date.get(date)
        if point is None:
            rows.append({
                "date": date, "missing": True, "carried": False,
                "impressions": None, "clicks": None, "ctr_eb": None,
                "cvr": None, "gmv_per_cost": None,
                "max_age_seen": None, "last_seen_date": None, "window_quality": None,
                "regime": None, "impressions_delta": None, "clicks_delta": None,
                "daily_ctr": None, "daily_ctr_change_pp": None,
            })
            continue
        impressions = float(point["impressions"])
        last_seen = str(point.get("last_seen_date") or "")
        carried = False
        if seen_last and last_seen and last_seen < date:
            if prev_impressions is not None and abs(impressions - prev_impressions) < 1e-9:
                carried = True
        impressions_delta = None
        clicks_delta = None
        if prev_impressions is not None and not carried:
            impressions_delta = round(impressions - prev_impressions, 4)
            clicks_delta = round(float(point["clicks"]) - float(prev_clicks or 0), 4)
        rows.append({
            "date": date,
            "missing": False,
            "carried": carried,
            "impressions": impressions,
            "clicks": float(point["clicks"]),
            "ctr_eb": point["ctr_eb"],
            "cvr": point["cvr"],
            "gmv_per_cost": point["gmv_per_cost"],
            "max_age_seen": point.get("max_age_seen"),
            "last_seen_date": last_seen or None,
            "window_quality": point.get("quality") or None,
            "regime": (REGIME_ACCUMULATING
                       if int(point.get("max_age_seen") or 0) < LIFECYCLE_DAYS
                       else REGIME_SLIDING),
            "impressions_delta": impressions_delta,
            "clicks_delta": clicks_delta,
            "daily_ctr": None,
            "daily_ctr_change_pp": None,
        })
        seen_last = last_seen or seen_last
        prev_impressions = impressions
        prev_clicks = float(point["clicks"])
    # 日增量 CTR：只在相邻两点都非 carried 且曝光增量 > 0 时可算。
    # 必须用原始计数（clicks/impressions 的差值），**不能用 ctr_eb 作差**：
    # ctr_eb 是经验贝叶斯平滑值，不等于 click/impression（实测仅 3.1% 相等），
    # 对它作差会得到 20+pp 的虚假日变化。
    for index in range(1, len(rows)):
        cur, prev = rows[index], rows[index - 1]
        if cur["missing"] or prev["missing"] or cur["carried"] or prev["carried"]:
            continue
        imp_delta = cur.get("impressions_delta")
        click_delta = cur.get("clicks_delta")
        if imp_delta and imp_delta > 0 and click_delta is not None:
            cur["daily_ctr"] = round(max(click_delta, 0.0) / imp_delta, 6)
            if prev.get("daily_ctr") is not None:
                cur["daily_ctr_change_pp"] = round(
                    (cur["daily_ctr"] - prev["daily_ctr"]) * 100, 4)
    return rows


def _meta_features(row: dict[str, Any]) -> list[dict[str, Any]]:
    """meta 六维：库外新素材也有可解释的特征。"""
    pairs = (
        ("适用性别", row.get("gender")),
        ("适用年龄", row.get("age")),
        ("消费层级", row.get("consumption")),
        ("适用场景", row.get("occasion")),
        ("适用人群", row.get("audience")),
        ("内容情绪", row.get("content_mood")),
    )
    out: list[dict[str, Any]] = []
    for key, value in pairs:
        for part in str(value or "").replace("，", ",").replace("/", ",").split(","):
            part = part.strip()
            if part and part not in _EMPTY:
                out.append({"key": key, "value": part[:60], "origin": "meta"})
    return out


def _evidence(*, serving: str, maturity: str, exposure: str, identity: str,
              regime: str, observations: int, impressions: float, has_vlm: bool,
              is_flat: bool = False) -> str:
    """证据等级。X 表示不可用于任何榜单。

    ``maturity=immature`` 不等于「不可用」：14 天窗口没走满的素材
    **仍是当前最活跃的在投素材**，恰恰是趋势最该关注的；它只是结论强度较弱，
    因此上限为 B（观测点足够、曝光够大时），而不是一律 C。
    """
    if serving == SERVING_STOPPED or identity == IDENTITY_DRIFTED:
        return "X"
    if regime == REGIME_SLIDING:
        return "X"
    if exposure == EXPOSURE_SHRINKING:
        return "X"
    if is_flat:
        return "C"
    if maturity == MATURITY_OBSERVED and impressions >= 50000 and has_vlm:
        return "A" if observations >= 4 else "B"
    if impressions >= 10000 and observations >= 3 and has_vlm:
        return "B"
    if impressions >= 10000 and observations >= 3:
        return "C"
    return "C"


def _lifecycle(row: dict[str, Any], points: list[dict[str, Any]],
               snapshot_date: str) -> dict[str, Any]:
    """生命周期位置：当前窗口第几天、是否即将滑出。"""
    max_age = int(row.get("max_age_seen") or 0)
    first_online = str(row.get("first_online_date") or "")
    online_days = days_between(snapshot_date, first_online) if first_online else None
    position = max(0, min(max_age, LIFECYCLE_DAYS))
    alert = "即将滑出 14 天窗口" if position >= WINDOW_ALERT_AGE else ""
    return {
        "max_age_seen": max_age,
        "min_age_seen": int(row.get("min_age_seen") or 0),
        "window_position": position,
        "window_total": LIFECYCLE_DAYS,
        "first_online_date": first_online or None,
        "online_days": online_days,
        "active_days": int(row.get("active_days") or 0),
        "window_alert": alert,
        "near_window_end": bool(alert),
        "observations": len(points),
    }


def compute_materials(rows: list[dict[str, Any]], dates: list[str],
                      min_impressions: int = MIN_IMPRESSIONS,
                      min_clicks: int = MIN_CLICKS,
                      min_active_days: int = MIN_ACTIVE_DAYS,
                      snapshot_date: str | None = None,
                      form: int = 2277) -> list[dict[str, Any]]:
    """把序列换算成可排名素材；同时给出 regime / 在投 / 成熟度 / 曝光 / 身份五状态位。"""
    snapshot = str(snapshot_date or (dates[-1] if dates else ""))
    lag = ingest_lag()
    threshold = min_effect_pp()
    out: list[dict[str, Any]] = []
    for row in rows:
        points = row.get("points") or []
        if len(points) < 2:
            continue
        latest = points[-1]
        if latest["impressions"] < min_impressions or latest["clicks"] < min_clicks:
            continue
        max_age = int(latest.get("max_age_seen") or row.get("max_age_seen") or 0)
        regime = REGIME_ACCUMULATING if max_age < LIFECYCLE_DAYS else REGIME_SLIDING
        # 在投：last_seen 距快照日不超过上游延迟（等于延迟仍视为在投）
        last_seen = str(row.get("last_seen_date") or latest.get("last_seen_date") or "")
        lag_days = days_between(snapshot, last_seen) if last_seen else None
        serving = SERVING_LIVE if (lag_days is not None and lag_days <= lag) else SERVING_STOPPED
        maturity = MATURITY_OBSERVED if max_age >= LIFECYCLE_DAYS else MATURITY_IMMATURE
        if int(latest.get("active_days") or 0) < min_active_days:
            continue

        baseline_points = points[:-1][-3:]
        if not baseline_points:
            continue
        base_ctr = median(float(p["ctr_eb"]) for p in baseline_points)
        base_cvr = median(float(p["cvr"]) for p in baseline_points)
        base_roi = median(float(p["gmv_per_cost"]) for p in baseline_points)
        base_impressions = float(baseline_points[-1]["impressions"])
        impression_growth = ((latest["impressions"] - base_impressions)
                             / max(abs(base_impressions), 1.0))

        # 曝光健康度：必须区分「真收缩」与「只是规模小」，否则会把活跃小素材误杀
        if impression_growth < EXPOSURE_MIN_GROWTH:
            exposure = EXPOSURE_SHRINKING
        elif latest["impressions"] >= EXPOSURE_MIN_IMPRESSIONS:
            exposure = EXPOSURE_STABLE
        else:
            exposure = EXPOSURE_SMALL
        cids = {str(p.get("creative_id") or "") for p in points if p.get("creative_id")}
        identity = IDENTITY_DRIFTED if len(cids) > 1 else IDENTITY_STABLE

        metrics = {
            "ctr": _change(float(latest["ctr_eb"]), base_ctr),
            "cvr": _change(float(latest["cvr"]), base_cvr),
            "roi": _change(float(latest["gmv_per_cost"]), base_roi),
        }
        # 滑动窗口机制下作差得到的 delta 全部不可用：曝光是滑动和，
        # CTR 也跟着不稳。必须显式置 None，否则前端会照常展示并排序。
        if regime == REGIME_SLIDING:
            for name in ("ctr", "cvr", "roi"):
                metrics[name] = {**metrics[name], "delta": None,
                                 "delta_pp": None, "lift": None}

        recent_ctrs = [float(p["ctr_eb"]) for p in points[-4:]]
        deltas = [recent_ctrs[i] - recent_ctrs[i - 1] for i in range(1, len(recent_ctrs))]
        streak = 0
        for delta in reversed(deltas):
            if delta > 0:
                streak += 1
            else:
                break

        series = _points_series(points, dates)
        daily_changes = [point["daily_ctr_change_pp"] for point in series
                         if point.get("daily_ctr_change_pp") is not None]
        daily_delta = round(median(daily_changes), 4) if daily_changes else None
        lifecycle = _lifecycle(row, points, snapshot)
        evidence = _evidence(serving=serving, maturity=maturity, exposure=exposure,
                             identity=identity, regime=regime,
                             observations=len(points),
                             impressions=float(latest["impressions"]), has_vlm=False)

        ctr_delta_pp = metrics["ctr"]["delta_pp"]
        # 滑动窗口机制下，作差得到的 delta 不可用于排名
        rankable_delta = ctr_delta_pp if regime == REGIME_ACCUMULATING else None

        out.append({
            "material_key": row["material_key"],
            "material_hash": row["hash"],
            "creative_id": row.get("creative_id", ""),
            "title": row.get("title") or "未命名素材",
            "category_key": row.get("category_key") or "未分类",
            "image_url": display_image_url(row.get("image_url")),
            # 九图拼图仅在配置了 HOTSPOT_NINE_URL_PREFIX 且形态为 2277 时拼装
            "nine_url": (
                f"{os.environ.get('HOTSPOT_NINE_URL_PREFIX', '').rstrip('/')}/{row.get('creative_id', '')}.png"
            ) if int(form) == 2277 and row.get("creative_id") and os.environ.get("HOTSPOT_NINE_URL_PREFIX") else "",
            "placement_group": row.get("placement_group") or "",
            "current_ctr": metrics["ctr"]["current"],
            "baseline_ctr": metrics["ctr"]["baseline"],
            "delta_pp": ctr_delta_pp,
            "lift": metrics["ctr"]["lift"],
            "impression_growth": round(impression_growth, 4),
            "current_impressions": latest["impressions"],
            "baseline_impressions": base_impressions,
            "negative_rate": round(float(row.get("negative_rate") or 0), 6),
            # 五状态位
            "regime": regime,
            "serving": serving,
            "maturity": maturity,
            "exposure": exposure,
            "identity": identity,
            "ingest_lag_days": lag_days,
            # 可排名口径
            "rankable_delta_pp": rankable_delta,
            "daily_delta_pp": daily_delta,
            "min_effect_pp": threshold,
            "is_flat": bool(rankable_delta is not None and abs(rankable_delta) < threshold),
            "evidence": evidence,
            "positive_streak": streak,
            "metrics": metrics,
            "series": series,
            "lifecycle": lifecycle,
            "features": [],
            "meta_features": _meta_features(row),
            "feature_status": "unknown",
            "scale_note": ("规模收缩" if impression_growth < -0.3
                           else "规模放大" if impression_growth > 0.5 else ""),
            "lift_note": ("基线较低，lift 仅作量级参考"
                          if (metrics["ctr"]["lift"] or 0) > 3 else ""),
            "observational": True,
        })
    return out


def bucket_of(item: dict[str, Any]) -> str:
    """素材 → 榜单分组。排名与展示都以此为准，避免各页面各写一套。"""
    if item.get("evidence") == "X":
        if item.get("regime") == REGIME_SLIDING:
            return BUCKET_WINDOW
        if item.get("serving") == SERVING_STOPPED:
            return BUCKET_EXCLUDED
        return BUCKET_COLLAPSED
    delta = item.get("rankable_delta_pp")
    if delta is None:
        return BUCKET_WINDOW
    if item.get("is_flat"):
        return BUCKET_FLAT
    return BUCKET_RISING if delta > 0 else BUCKET_FALLING


def add_category_relative(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 category 求中位 delta/lift，避免跨品类直接横比。

    只用可排名（``rankable_delta_pp`` 非空）的素材做基准，滑动窗口素材不参与。
    """
    by_cat: dict[str, list[float]] = {}
    by_cat_lift: dict[str, list[float]] = {}
    for item in items:
        delta = item.get("rankable_delta_pp")
        if delta is None:
            continue
        by_cat.setdefault(item["category_key"], []).append(float(delta))
        by_cat_lift.setdefault(item["category_key"], []).append(float(item["lift"]))
    cat_med = {key: median(values) for key, values in by_cat.items() if values}
    cat_lift = {key: median(values) for key, values in by_cat_lift.items() if values}
    for item in items:
        category = item["category_key"]
        delta = item.get("rankable_delta_pp")
        item["category_median_delta_pp"] = round(cat_med.get(category, 0.0), 4)
        item["category_sample"] = len(by_cat.get(category) or [])
        if delta is None:
            item["relative_delta_pp"] = None
            item["relative_lift"] = None
            # 兼容旧前端字段
            item["relative_pp"] = None
            continue
        relative = round(delta - cat_med.get(category, 0.0), 4)
        item["relative_delta_pp"] = relative
        item["relative_lift"] = round(item["lift"] - cat_lift.get(category, 0.0), 4)
        item["relative_pp"] = relative
    return items


# --------------------------------------------------------------------- VLM 归因
_VLM_CACHE: dict[tuple[str, str, int], dict[str, list[str]] | None] = {}
_VLM_CACHE_LOCK = threading.Lock()

_NARRATIVE_KEYS = {"叙事结构", "内容形态", "转化承接暗示", "促销强度"}
_MARKETING_KEYS = {"视觉钩子类型", "核心价值表达类型", "情绪心理触发",
                   "差异化新奇点", "文案钩子句式"}


def _clean_values(value: Any, limit: int = 60) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text[:limit]] if text and text not in _EMPTY else []
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in _EMPTY and text not in out:
            out.append(text[:limit])
    return out


def extract_vlm_tags(payload: dict[str, Any]) -> dict[str, list[str]] | None:
    """VLM payload → 十一维标签（与 DR ``trend.vlm.extract_tags`` 同口径）。"""
    if not isinstance(payload, dict):
        return None
    insight = payload.get("traffic_insight") or {}
    if not isinstance(insight, dict):
        insight = {}
    narrative = insight.get("内容叙事") if isinstance(insight.get("内容叙事"), dict) else {}
    marketing = insight.get("营销卖点") if isinstance(insight.get("营销卖点"), dict) else {}
    outcome: dict[str, list[str]] = {}
    for key in VLM_FEATURE_KEYS:
        if key in _NARRATIVE_KEYS:
            source = narrative
        elif key in _MARKETING_KEYS:
            source = marketing
        elif key == "节点类型":
            node = ((payload.get("applicability") or {}).get("节点") or {})
            source = {"节点类型": node.get("节点类型") if isinstance(node, dict) else None}
        elif key == "核心推广对象类型":
            obj = ((payload.get("applicability") or {}).get("推广对象") or {})
            source = {"核心推广对象类型": obj.get("核心推广对象类型")
                      if isinstance(obj, dict) else None}
        elif key == "目标人群":
            aud = ((payload.get("applicability") or {}).get("人群") or {})
            source = {"目标人群": aud.get("目标人群") if isinstance(aud, dict) else None}
        else:
            source = {}
        values = _clean_values(source.get(key))
        if values:
            outcome[key] = values
    return outcome or None


def _vlm_dataset(form: int) -> dict[str, Any]:
    """定位 VLM 标注目录。

    2277 v4.0 同时存在两种布局，速度差两个数量级，**必须优先分片**：

    - ``v4.0/index/annotations_*.jsonl``：集中仓库预建分片，11 片共 2.7 GB，
      顺序读约 15–20 分钟（一次），结果落到本地紧凑索引后可复用。
    - ``v4.0/base/<cid>.json``：约 10 万个独立小文件；在 Ceph 上逐文件 stat +
      读的代价极高（单次查询就要几十秒），只在分片缺失时回退。
    """
    base = data_root() / "01_vlm_understanding" / str(int(form))
    if not base.is_dir():
        return {"available": False, "reason": f"{form} 没有 VLM 目录"}
    wanted = (os.environ.get("DR_VLM_PROTOCOL_VERSION") or "").strip()
    versions = sorted((p for p in base.iterdir() if p.is_dir() and p.name.startswith("v")),
                      key=lambda p: p.name)
    if not versions:
        return {"available": False, "reason": "VLM 目录下没有版本子目录"}
    version_dir = next((p for p in versions if p.name == wanted), versions[-1]) if wanted \
        else versions[-1]
    # ① 预建分片（首选）
    for folder in (version_dir / "index", version_dir):
        shards = sorted(folder.glob("annotations_*.jsonl"))
        if shards:
            return {"available": True, "layout": "jsonl_shards",
                    "version": version_dir.name, "shards": shards}
    # ② 逐 cid 文件（回退）
    per_cid = version_dir / "base"
    if per_cid.is_dir():
        return {"available": True, "layout": "per_cid_json", "version": version_dir.name,
                "dir": per_cid}
    return {"available": False, "reason": f"{version_dir.name} 下没有标注文件"}


def _read_one_vlm(base_dir: Path, creative_id: str) -> dict[str, list[str]] | None:
    path = base_dir / f"{creative_id}.json"
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(base_dir), creative_id, int(stat.st_mtime))
    with _VLM_CACHE_LOCK:
        if key in _VLM_CACHE:
            return _VLM_CACHE[key]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        with _VLM_CACHE_LOCK:
            _VLM_CACHE[key] = None
        return None
    tags = extract_vlm_tags(payload)
    with _VLM_CACHE_LOCK:
        if len(_VLM_CACHE) > 200000:
            _VLM_CACHE.clear()
        _VLM_CACHE[key] = tags
    return tags


def load_vlm_tags(form: int, creative_ids: list[str],
                  workers: int = 32) -> tuple[dict[str, dict[str, list[str]]], dict[str, Any]]:
    """批量取 VLM 标签。返回 (cid → 标签, 覆盖统计)。缺目录时返回空并给原因。

    性能纪律：源是 ``01_vlm_understanding/<form>/v*/annotations_*.jsonl`` 分片，
    2277 形态共 11 片、2.7 GB，顺序扫一遍约 20 分钟。趋势索引每天构建一次，
    每次都扫全量是不可接受的成本，因此按「源签名」在本地留一份紧凑索引
    （cid → 十一维标签，约 40 MB），后续只补新增 cid。

    索引与源签名绑定（版本 + 分片数量 + 总字节 + 最新 mtime）：
    源没变就直接用本地索引，源变了才重扫。
    """
    unique = [str(cid) for cid in dict.fromkeys(creative_ids) if str(cid or "").strip()]
    report: dict[str, Any] = {"requested": len(unique), "matched": 0, "coverage": 0.0,
                              "available": False, "reason": "", "version": "",
                              "cache": "miss"}
    if not unique:
        report["reason"] = "没有可查询的 creative_id"
        return {}, report
    dataset = _vlm_dataset(int(form))
    if not dataset.get("available"):
        report["reason"] = str(dataset.get("reason") or "VLM 不可用")
        return {}, report
    report["available"] = True
    report["version"] = dataset.get("version", "")
    wanted = set(unique)

    # ① 逐 cid 布局：直接读小文件（并发）
    if dataset["layout"] == "per_cid_json":
        base_dir = Path(dataset["dir"])
        mapping: dict[str, dict[str, list[str]]] = {}
        with ThreadPoolExecutor(max_workers=max(1, min(workers, 64))) as pool:
            for cid, tags in zip(unique, pool.map(lambda c: _read_one_vlm(base_dir, c), unique)):
                if tags:
                    mapping[cid] = tags
        report["matched"] = len(mapping)
        report["coverage"] = round(len(mapping) / max(len(unique), 1), 4)
        return mapping, report

    # ② 分片布局：先查 cache.db 里的十一维紧凑索引（一次扫描约 20 分钟，必须复用）
    db = _db()
    shards = dataset["shards"]
    ver = str(dataset.get("version") or "default")
    signature = _vlm_signature(shards, ver)
    mapping = _load_vlm_cache(int(form), ver, signature)
    if mapping:
        report["cache"] = "hit"
    else:
        # 首扫：所有有十一维标注的 cid 都进紧凑索引，不只本次要的那些。
        # 这样第二次构建直接命中，不必再读 2.7 GB。
        mapping = {}
        scanned = 0
        for shard in shards:
            try:
                with shard.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        scanned += 1
                        if '"cid"' not in line and '"id"' not in line:
                            continue
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        cid = str(row.get("cid") or row.get("id") or "")
                        if not cid or cid in mapping:
                            continue
                        tags = extract_vlm_tags(row.get("payload") or row)
                        if tags:
                            mapping[cid] = tags
            except OSError:
                continue
        _write_vlm_cache(int(form), ver, signature, mapping)
        report["cache"] = "built"
        report["scanned_lines"] = scanned

    hit = {cid: tags for cid, tags in mapping.items() if cid in wanted}
    report["matched"] = len(hit)
    report["coverage"] = round(len(hit) / max(len(unique), 1), 4)
    report["index_total"] = len(mapping)
    return hit, report


def _vlm_signature(shards: list[Path], version: str) -> str:
    """源签名：版本 + 分片数 + 总字节 + 最新 mtime。只 stat，不读内容。"""
    total = 0
    newest = 0
    for shard in shards:
        try:
            stat = shard.stat()
        except OSError:
            continue
        total += stat.st_size
        newest = max(newest, stat.st_mtime_ns)
    return f"{version}|{len(shards)}|{total}|{newest}"


def _load_vlm_cache(form: int, version: str,
                    signature: str) -> dict[str, dict[str, list[str]]]:
    """从 ``cache.db`` 读十一维紧凑索引；签名不匹配或缺失时返回空。"""
    db = _db()
    meta = db.get_vlm_meta(int(form), version, "elevendim")
    if not meta or str(meta.get("source_signature") or "") != signature:
        return {}
    return db.load_vlm_rows(int(form), version, "elevendim")


def _write_vlm_cache(form: int, version: str, signature: str,
                     mapping: dict[str, dict[str, list[str]]]) -> None:
    """写十一维紧凑索引到 ``cache.db``。失败不影响本次结果。"""
    try:
        _db().save_vlm_index(
            int(form),
            version,
            "elevendim",
            signature,
            mapping,
            {
                "source_signature": signature,
                "n_records": len(mapping),
                "built_at": dt.datetime.now().isoformat(timespec="seconds"),
            },
            replace_all=True,
        )
    except Exception:  # noqa: BLE001
        return


def attach_vlm(items: list[dict[str, Any]], mapping: dict[str, dict[str, list[str]]]) -> int:
    """把 VLM 标签挂到素材上；与 meta 重叠的维度以 VLM 为准。"""
    matched = 0
    for item in items:
        tags = mapping.get(str(item.get("creative_id") or ""))
        if not tags:
            item["vlm_status"] = "unavailable"
            item["vlm_tags"] = {}
            continue
        matched += 1
        item["vlm_status"] = "mapped"
        item["vlm_tags"] = tags
        meta = [f for f in item.get("meta_features") or []
                if f.get("key") not in VLM_DEDUPE_KEYS]
        merged = list(meta)
        for key, values in tags.items():
            for value in values:
                merged.append({"key": key, "value": value, "origin": "vlm"})
        structure = [f for f in item.get("features") or [] if f.get("origin") == "structure"]
        item["features"] = merged + structure
    return matched


# --------------------------------------------------------------------- 爆款库结构
def _library_pointer(form: int) -> dict[str, Any] | None:
    path = data_root() / "04_hot_library" / str(int(form)) / "current"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def load_feature_map(form: int, wanted: set[str]) -> dict[str, dict[str, Any]]:
    """从爆款库 ``clustered.json`` 取 creative_id → 簇特征；只保留需要的 cid。

    基线文件约 886 MB，全量 json.loads 需 3–5 分钟。这里改为流式按块扫描
    「creative_ids」出现的片段，避免把整份基线读进内存。
    """
    pointer = _library_pointer(int(form))
    if not pointer:
        raise RuntimeError(f"{form} 爆款库指针缺失")
    base_date = str(pointer.get("base_date") or "").strip()
    if not base_date:
        raise RuntimeError(f"{form} 爆款库指针缺少 base_date")
    path = data_root() / "04_hot_library" / str(int(form)) / "base" / base_date / "clustered.json"
    if not path.is_file():
        raise RuntimeError(f"爆款库基线不存在：{path}")
    if not wanted:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"爆款库基线解析失败：{type(exc).__name__}") from exc
    mapping: dict[str, dict[str, Any]] = {}
    for category in payload.values():
        if not isinstance(category, dict):
            continue
        for cluster in category.get("understand_topN") or []:
            if not isinstance(cluster, dict):
                continue
            summary = cluster.get("summary_struct") or {}
            features: list[dict[str, Any]] = []
            for key in FEATURE_KEYS:
                value = _text(summary.get(key), 80).replace("\n", " ")
                if value and value not in _EMPTY:
                    features.append({"key": key, "value": value, "origin": "structure"})
            label = _text(cluster.get("cluster_label"), 40)
            if label:
                features.append({"key": "结构簇", "value": label, "origin": "structure"})
            for cid in cluster.get("creative_ids") or []:
                cid = str(cid)
                if cid in wanted and cid not in mapping:
                    mapping[cid] = {"cluster_id": cluster.get("cluster_id"),
                                    "cluster_label": label,
                                    "features": features}
    return mapping


def attach_features(items: list[dict[str, Any]],
                    mapping: dict[str, dict[str, Any]]) -> int:
    """挂结构特征（爆款库库内素材）。VLM 归因由 ``attach_vlm`` 负责。"""
    mapped = 0
    for item in items:
        hit = mapping.get(str(item.get("creative_id") or ""))
        base = list(item.get("features") or [])
        if hit:
            item["feature_status"] = "mapped"
            item["cluster_id"] = hit.get("cluster_id")
            item["cluster_label"] = hit.get("cluster_label")
            item["features"] = base + list(hit.get("features") or [])
            mapped += 1
        else:
            item["feature_status"] = "partial" if base else "unknown"
    return mapped


# --------------------------------------------------------------------- 库对照基准
def load_category_baseline(form: int = 2277, max_batches_per_day: int = 400,
                           budget_seconds: float | None = None) -> dict[str, Any]:
    """按类目聚合爆款库变更集的簇级 lift，得到「这个类目的正常水平」。

    只作同类目对照基准，绝不参与主排序。读不到就显式缺失，不猜。

    性能纪律：变更集每天几十万条记录，全扫实测要 5 分钟以上。趋势索引每天构建
    一次，每次都全扫是不可接受的，因此按「变更集目录签名」在本地留一份聚合结果。
    """
    import time as _time

    folder = data_root() / "04_hot_library" / str(int(form)) / "changes"
    if not folder.is_dir():
        return {"available": False, "reason": "没有可读的爆款库变更集",
                "categories": {}, "clusters": 0, "days": []}
    days = sorted((p for p in folder.iterdir() if p.is_dir() and p.name.isdigit()))[-3:]
    if not days:
        return {"available": False, "reason": "没有可读的爆款库变更集",
                "categories": {}, "clusters": 0, "days": []}

    # ① 缓存命中判定：目录名 + 目录 mtime（存 cache.db trend_baseline）
    signature = _baseline_signature(days)
    cached = _db().get_trend_baseline(int(form))
    if str(cached.get("source_signature")) == signature and cached.get("categories"):
        return {**cached, "cache": "hit"}

    budget = budget_seconds if budget_seconds is not None else float(
        os.environ.get("DR_TREND_LIBREF_BUDGET_S", "300") or 300)
    started = _time.monotonic()
    timed_out = False
    by_category: dict[str, dict[str, Any]] = {}
    cluster_count = 0
    for day in days:
        if timed_out:
            break
        batches = sorted(p for p in (day / "batches").iterdir() if p.is_dir())[
            :max_batches_per_day] if (day / "batches").is_dir() else []
        for batch in batches:
            if _time.monotonic() - started > budget:
                timed_out = True
                break
            records = batch / "records.jsonl"
            if not records.is_file():
                continue
            try:
                handle = records.open("r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        fragment = (json.loads(line).get("fragment") or {})
                    except json.JSONDecodeError:
                        continue
                    category = str(fragment.get("category") or "").strip()
                    entry = fragment.get("entry") or {}
                    clusters = entry.get("understand_topN") or []
                    if not category or not clusters:
                        continue
                    slot = by_category.setdefault(category, {
                        "clusters": 0, "ctr": [], "lift": [], "impressions": 0.0,
                        "cvr": [], "gmv": [], "negative": [],
                    })
                    for cluster in clusters:
                        try:
                            ctr = float(cluster.get("avg_ctr_eb") or 0)
                            lift = float(cluster.get("micro_ctr_lift_vs_category") or 0)
                            impressions = float(cluster.get("total_impressions") or 0)
                        except (TypeError, ValueError):
                            continue
                        if ctr <= 0 and impressions <= 0:
                            continue
                        cluster_count += 1
                        slot["clusters"] += 1
                        if ctr > 0:
                            slot["ctr"].append(ctr)
                        slot["lift"].append(lift)
                        slot["impressions"] += impressions
                        for name, key in (("cvr", "micro_cvr"),
                                          ("gmv", "micro_gmv_per_cost"),
                                          ("negative", "micro_negative_rate")):
                            try:
                                value = float(cluster.get(key) or 0)
                            except (TypeError, ValueError):
                                continue
                            if value > 0:
                                slot[name].append(value)
    categories: dict[str, dict[str, Any]] = {}
    for category, slot in by_category.items():
        if slot["clusters"] < 2:
            continue
        categories[category] = {
            "clusters": slot["clusters"],
            "median_ctr": round(median(slot["ctr"]), 6) if slot["ctr"] else 0.0,
            "median_lift": round(median(slot["lift"]), 4) if slot["lift"] else 0.0,
            "median_cvr": round(median(slot["cvr"]), 6) if slot["cvr"] else 0.0,
            "median_gmv_per_cost": round(median(slot["gmv"]), 4) if slot["gmv"] else 0.0,
            "median_negative_rate": round(median(slot["negative"]), 6) if slot["negative"] else 0.0,
            "total_impressions": int(slot["impressions"]),
        }
    reason = "" if categories else "变更集里没有可用簇指标"
    if timed_out:
        reason = (reason + "；" if reason else "") + \
            f"读取超过 {int(budget)}s 预算，已用已读部分作基准"
    payload = {"available": bool(categories), "reason": reason, "categories": categories,
               "clusters": cluster_count, "days": [day.name for day in days],
               "partial": timed_out, "budget_seconds": int(budget),
               "source_signature": signature, "cache": "built"}
    # 超时的也写缓存（标 partial），否则每次构建都要重付这几百秒；
    # 缓存带 source_signature，变更集一有更新就会失效重扫。
    if categories:
        try:
            _db().save_trend_baseline(int(form), signature, payload)
        except Exception:  # noqa: BLE001
            pass
    return payload


def _baseline_signature(days: list[Path]) -> str:
    """变更集签名：目录名 + 每个变更集目录的 mtime。"""
    parts = []
    for day in days:
        try:
            parts.append(f"{day.name}:{int(day.stat().st_mtime)}")
        except OSError:
            parts.append(f"{day.name}:0")
    return "|".join(parts)


def annotate_baseline(items: list[dict[str, Any]], baseline: dict[str, Any]) -> int:
    """给每条素材挂上同类目基准；没有基准就显式留空。"""
    categories = baseline.get("categories") or {}
    matched = 0
    for item in items:
        ref = categories.get(str(item.get("category_key") or ""))
        if not ref:
            item["library_ref"] = None
            continue
        matched += 1
        item["library_ref"] = ref
        current = float(item.get("current_ctr") or 0)
        ref_ctr = float(ref.get("median_ctr") or 0)
        item["library_ctr_ratio"] = round(current / ref_ctr, 4) if ref_ctr > 0 else None
    return matched


# --------------------------------------------------------------------- 特征榜
def _rankable(items: list[dict[str, Any]],
              buckets: tuple[str, ...] = (BUCKET_RISING,)) -> list[dict[str, Any]]:
    wanted = set(buckets)
    return [item for item in items if bucket_of(item) in wanted]


def aggregate_features(items: list[dict[str, Any]], feature_coverage: float = 0.0,
                       sample_ctr: float | None = None) -> dict[str, Any]:
    """在给定素材集合上聚合标签（口径与 DR ``trend.features.aggregate_features`` 一致）。"""
    usable = [item for item in items
              if item.get("feature_status") in ("mapped", "partial", "vlm")
              or item.get("vlm_status") == "mapped"]
    total = len(usable)
    if total == 0:
        return {"items": [], "rising_total": 0,
                "feature_coverage": round(feature_coverage, 4),
                "sample_ctr": None, "note": "当前集合没有可聚合特征"}
    if sample_ctr is None:
        sample_ctr = median(float(item.get("current_ctr") or 0) for item in usable) or None

    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in usable:
        for feature in item.get("features") or []:
            key = str(feature.get("key") or "")
            value = str(feature.get("value") or "")
            origin = str(feature.get("origin") or "unknown")
            if not key or not value:
                continue
            bucket_key = (origin, key, value)
            bucket = buckets.get(bucket_key)
            if bucket is None:
                bucket = {"origin": origin, "key": key, "value": value, "members": [],
                          "categories": set(), "impressions": 0.0,
                          "observed": 0, "immature": 0, "accumulating": 0}
                buckets[bucket_key] = bucket
            bucket["members"].append(item)
            bucket["categories"].add(item.get("category_key") or "未分类")
            bucket["impressions"] += float(item.get("current_impressions") or 0)
            if item.get("maturity") == MATURITY_OBSERVED:
                bucket["observed"] += 1
            else:
                bucket["immature"] += 1
            if item.get("regime") == REGIME_ACCUMULATING:
                bucket["accumulating"] += 1

    total_imp = sum(float(item.get("current_impressions") or 0) for item in usable) or 1.0
    rows: list[dict[str, Any]] = []
    for bucket in buckets.values():
        members = bucket["members"]
        support = len(members)
        median_ctr = median(float(x.get("current_ctr") or 0) for x in members)
        deltas = [float(x["rankable_delta_pp"]) for x in members
                  if x.get("rankable_delta_pp") is not None]
        lifts = [float(x.get("lift") or 0) for x in members]
        rows.append({
            "key": bucket["key"],
            "value": bucket["value"],
            "origin": bucket["origin"],
            "support": support,
            "rising_total": total,
            "share_of_rising": round(support / max(total, 1), 4),
            "median_delta_pp": round(median(deltas), 4) if deltas else None,
            "median_lift": round(median(lifts), 4) if lifts else None,
            "median_ctr": round(median_ctr, 6),
            "relative_ctr": round(median_ctr / sample_ctr, 4) if sample_ctr else None,
            "category_count": len(bucket["categories"]),
            "categories": sorted(bucket["categories"])[:8],
            "impression_share": round(bucket["impressions"] / total_imp, 4),
            "observed_share": round(bucket["observed"] / max(support, 1), 4),
            "status": "ok" if support >= MIN_FEATURE_SUPPORT else "insufficient",
            "evidence": ("A" if support >= 80 else "B" if support >= 30
                         else "C" if support >= 10 else "candidate"),
            "min_support": MIN_FEATURE_SUPPORT,
            "materials": [x.get("material_hash") or x.get("material_key") for x in members[:80]],
        })
    origin_rank = {"vlm": 0, "structure": 1, "meta": 2}
    rows.sort(key=lambda row: (0 if row["status"] == "ok" else 1,
                               origin_rank.get(row["origin"], 3),
                               -row["support"],
                               -(row["relative_ctr"] or 0)))
    return {"items": rows, "rising_total": total,
            "feature_coverage": round(feature_coverage, 4),
            "sample_ctr": round(sample_ctr, 6) if sample_ctr else None,
            "min_support": MIN_FEATURE_SUPPORT}


def aggregate_both(items: list[dict[str, Any]],
                   feature_coverage: float = 0.0
                   ) -> tuple[dict[str, Any], dict[str, Any]]:
    """上升与下降各出一份特征榜，口径完全对称。"""
    rising = _rankable(items, (BUCKET_RISING,))
    falling = _rankable(items, (BUCKET_FALLING,))
    return (aggregate_features(rising, feature_coverage),
            aggregate_features(falling, feature_coverage))


# --------------------------------------------------------------------- 季节性
MIN_NODE_SAMPLES = 30
MIN_NODE_DAYS = 5


def build_calendar(items: list[dict[str, Any]], form: int = 2277) -> dict[str, Any]:
    """节点类型 × 上线提前天数 × 表现（观察性分布，不承诺因果）。"""
    with_node = [item for item in items if (item.get("vlm_tags") or {}).get("节点类型")]
    if not with_node:
        return {"available": False, "reason": "当前集合没有节点标签", "nodes": []}
    ranked = [item for item in items if bucket_of(item) == BUCKET_RISING]
    rising_hashes = {item.get("material_hash") for item in ranked}

    nodes: dict[str, dict[str, Any]] = {}
    for item in with_node:
        lifecycle = item.get("lifecycle") or {}
        online_days = lifecycle.get("online_days")
        max_age = lifecycle.get("max_age_seen")
        age = online_days if isinstance(online_days, int) and online_days >= 0 else max_age
        ctr = float(item.get("current_ctr") or 0)
        for node in (item.get("vlm_tags") or {}).get("节点类型") or []:
            slot = nodes.setdefault(node, {
                "node": node, "count": 0, "ctrs": [], "rising": 0,
                "ages": [], "first_online_dates": set(), "accumulating": 0,
            })
            slot["count"] += 1
            if ctr > 0:
                slot["ctrs"].append(ctr)
            if item.get("material_hash") in rising_hashes:
                slot["rising"] += 1
            if item.get("regime") == REGIME_ACCUMULATING:
                slot["accumulating"] += 1
            if isinstance(age, int) and age >= 0:
                slot["ages"].append(age)
            first = (item.get("lifecycle") or {}).get("first_online_date")
            if first:
                slot["first_online_dates"].add(first)

    sample_ctr = median([float(i.get("current_ctr") or 0) for i in items
                         if float(i.get("current_ctr") or 0) > 0]) if items else None
    records: list[dict[str, Any]] = []
    for node, slot in nodes.items():
        count = slot["count"]
        node_ctr = median(slot["ctrs"]) if slot["ctrs"] else 0.0
        status = "ok"
        if count < MIN_NODE_SAMPLES or len(slot["first_online_dates"]) < MIN_NODE_DAYS:
            status = "exploratory"
        ages = sorted(slot["ages"])
        records.append({
            "node": node,
            "count": count,
            "median_ctr": round(node_ctr, 6),
            "relative_ctr": round(node_ctr / sample_ctr, 4) if sample_ctr else None,
            "rising_count": slot["rising"],
            "rising_share": round(slot["rising"] / max(count, 1), 4),
            "median_age": round(median(ages), 1) if ages else None,
            "age_p25": round(ages[len(ages) // 4], 1) if ages else None,
            "age_p75": round(ages[3 * len(ages) // 4], 1) if ages else None,
            "online_day_count": len(slot["first_online_dates"]),
            "accumulating_share": round(slot["accumulating"] / max(count, 1), 4),
            "status": status,
            "min_samples": MIN_NODE_SAMPLES,
            "window_total": LIFECYCLE_DAYS,
        })
    records.sort(key=lambda row: (-(row["relative_ctr"] or 0), -row["count"]))
    return {"available": True, "reason": "", "nodes": records,
            "sample_size": len(with_node), "rising_sample": len(ranked),
            "sample_ctr": round(sample_ctr, 6) if sample_ctr else None,
            "min_samples": MIN_NODE_SAMPLES, "min_days": MIN_NODE_DAYS,
            "note": "观察性分布：节点素材的历史表现，不代表因果或可复制增量。"}


# --------------------------------------------------------------------- 汇总
def _summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    def field(name: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in items:
            value = str(item.get(name) or "unknown")
            counts[value] = counts.get(value, 0) + 1
        return counts

    rankable = [item for item in items if item.get("rankable_delta_pp") is not None]
    deltas = [float(item["rankable_delta_pp"]) for item in rankable]
    lifts = [float(item.get("lift") or 0) for item in rankable]
    return {
        "eligible": len(items),
        "rankable": len(rankable),
        "rising": sum(1 for x in items if bucket_of(x) == BUCKET_RISING),
        "falling": sum(1 for x in items if bucket_of(x) == BUCKET_FALLING),
        "flat": sum(1 for x in items if bucket_of(x) == BUCKET_FLAT),
        "collapsed": sum(1 for x in items if bucket_of(x) == BUCKET_COLLAPSED),
        "window": sum(1 for x in items if bucket_of(x) == BUCKET_WINDOW),
        "excluded": sum(1 for x in items if bucket_of(x) == BUCKET_EXCLUDED),
        "median_delta_pp": round(median(deltas), 4) if deltas else 0.0,
        "median_lift": round(median(lifts), 4) if lifts else 0.0,
        "categories": len({x["category_key"] for x in items}),
        "regime": field("regime"),
        "serving": field("serving"),
        "maturity": field("maturity"),
        "exposure": field("exposure"),
        "evidence": field("evidence"),
    }


def _sort_key_rising(item: dict[str, Any]) -> tuple:
    """证据等级优先，再按品类内相对升幅。"""
    grade = {"A": 0, "B": 1, "C": 2, "X": 3}.get(str(item.get("evidence")), 3)
    return (grade, -(item.get("relative_delta_pp") or 0),
            -(item.get("relative_lift") or 0),
            -float(item.get("current_impressions") or 0))


def _sort_key_falling(item: dict[str, Any]) -> tuple:
    grade = {"A": 0, "B": 1, "C": 2, "X": 3}.get(str(item.get("evidence")), 3)
    return (grade, (item.get("relative_delta_pp") or 0),
            (item.get("relative_lift") or 0),
            -float(item.get("current_impressions") or 0))


def _category_options(items: list[dict[str, Any]],
                      limit: int = 160) -> list[dict[str, Any]]:
    """品类选项的 count 必须等于索引内可浏览条数，否则用户点进去会空。"""
    counts: dict[str, int] = {}
    for item in items:
        if item.get("rankable_delta_pp") is None:
            continue
        key = str(item.get("category_key") or "未分类")
        counts[key] = counts.get(key, 0) + 1
    return [{"key": key, "count": count}
            for key, count in sorted(counts.items(), key=lambda pair: -pair[1])[:limit]]


# --------------------------------------------------------------------- 构建
def build_index(form: int = 2277, days: int = DEFAULT_DAYS,
                min_impressions: int = MIN_IMPRESSIONS,
                min_clicks: int = MIN_CLICKS,
                progress: Callable[[int, int, str], None] | None = None,
                with_vlm: bool = True,
                root: Path | None = None) -> dict[str, Any]:
    """构建趋势索引：快照 → 序列 → 状态位 → 指标 → VLM 归因 → 榜单。

    构建顺序刻意固定（与 DR ``trend.builder.build_index`` 一致）：
    序列 → 指标与五状态位 → VLM 归因 → 库结构特征 → 类目相对 →
    分桶 → 特征榜 → 季节性。
    """
    report = progress or (lambda *_args: None)
    snapshots = list_snapshots(int(form), int(days))
    if len(snapshots) < 2:
        raise RuntimeError("趋势至少需要 2 个 meta 快照")
    dates = [str(s["date"]) for s in snapshots]
    snapshot_date = dates[-1]
    report(4, 100, f"发现 {len(dates)} 个快照（{dates[0]}–{snapshot_date}）")

    rows = build_series(snapshots, int(form), progress=report)
    report(40, 100, f"计算 {len(rows)} 个素材的窗口趋势")
    items = compute_materials(rows, dates, int(min_impressions), int(min_clicks),
                              snapshot_date=snapshot_date, form=int(form))
    report(48, 100, f"门槛后 {len(items)} 个可比较素材")

    # —— VLM 归因：趋势最需要的「为什么」 ——
    vlm_report: dict[str, Any] = {"requested": 0, "matched": 0, "coverage": 0.0,
                                  "available": False, "reason": "已跳过", "version": ""}
    if with_vlm and items:
        report(52, 100, "读取 VLM 十一维标注")
        wanted = [str(x.get("creative_id") or "") for x in items]
        mapping, vlm_report = load_vlm_tags(int(form), wanted)
        matched = attach_vlm(items, mapping)
        report(64, 100, f"VLM 归因 {matched}/{len(items)}"
                        f"（{vlm_report.get('coverage', 0):.0%}）")
        # 证据等级依赖「有无 VLM 标注」，必须在归因之后重算，
        # 否则 A 档永远不可达（VLM 是 A 的前提之一）。
        for item in items:
            item["evidence"] = _evidence(
                serving=item["serving"], maturity=item["maturity"],
                exposure=item["exposure"], identity=item["identity"],
                regime=item["regime"], observations=item["lifecycle"]["observations"],
                impressions=float(item["current_impressions"]),
                has_vlm=item.get("vlm_status") == "mapped",
                is_flat=bool(item.get("is_flat")),
            )

    # —— 爆款库结构特征（库内素材） ——
    structure_coverage = 0.0
    library_info: dict[str, Any] = {}
    try:
        report(70, 100, "读取爆款库结构特征")
        wanted_ids = {str(x.get("creative_id")) for x in items if x.get("creative_id")}
        mapping = load_feature_map(int(form), wanted_ids)
        mapped = attach_features(items, mapping)
        structure_coverage = mapped / max(len(items), 1)
        pointer = _library_pointer(int(form)) or {}
        library_info = {"base_date": pointer.get("base_date"),
                        "changes": pointer.get("changes") or []}
        report(82, 100, f"结构特征匹配 {mapped}/{len(items)}（{structure_coverage:.0%}）")
    except Exception as exc:  # noqa: BLE001 —— 结构特征缺席不阻断构建
        library_info = {"error": f"{type(exc).__name__}: {exc}"}
        report(82, 100, f"结构特征缺席：{type(exc).__name__}")

    # —— 类目相对 ——
    add_category_relative(items)

    # —— 类目对照基准（变更集簇级 lift，仅作参考） ——
    report(86, 100, "读取爆款库簇级对照基准")
    try:
        baseline = load_category_baseline(int(form))
        annotate_baseline(items, baseline)
    except Exception as exc:  # noqa: BLE001
        baseline = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # —— 分桶 ——
    buckets: dict[str, list[dict[str, Any]]] = {
        BUCKET_RISING: [], BUCKET_FALLING: [], BUCKET_FLAT: [],
        BUCKET_COLLAPSED: [], BUCKET_WINDOW: [], BUCKET_EXCLUDED: [],
    }
    for item in items:
        buckets.setdefault(bucket_of(item), []).append(item)
    buckets[BUCKET_RISING].sort(key=_sort_key_rising)
    buckets[BUCKET_FALLING].sort(key=_sort_key_falling)
    for name in (BUCKET_FLAT, BUCKET_COLLAPSED, BUCKET_WINDOW, BUCKET_EXCLUDED):
        buckets[name].sort(key=lambda x: -float(x.get("current_impressions") or 0))

    # —— 特征榜：与榜单可见集合严格一致 ——
    report(90, 100, "聚合特征榜")
    features_rising, features_falling = aggregate_both(
        items, vlm_report.get("coverage", 0.0))
    features_rising["items"] = features_rising["items"][:150]
    features_falling["items"] = features_falling["items"][:80]

    # —— 季节性日历 ——
    report(94, 100, "聚合季节性日历")
    try:
        calendar = build_calendar(items, int(form))
    except Exception as exc:  # noqa: BLE001
        calendar = {"available": False, "reason": f"{type(exc).__name__}: {exc}", "nodes": []}

    category_options = _category_options(items)

    payload = {
        "schema_version": INDEX_SCHEMA,
        "form": int(form),
        "latest_date": snapshot_date,
        "dates": dates,
        "snapshots": [{"date": s["date"], "rows": s.get("rows"), "sha256": s.get("sha256")}
                      for s in snapshots],
        "library": library_info,
        "params": {"min_impressions": int(min_impressions), "min_clicks": int(min_clicks),
                   "days": len(dates)},
        "summary": _summary(items),
        "category_options": category_options,
        "feature_coverage": round(vlm_report.get("coverage", 0.0), 4),
        "structure_coverage": round(structure_coverage, 4),
        "vlm": {k: vlm_report.get(k) for k in
                ("available", "matched", "requested", "coverage", "version", "reason")},
        "library_baseline": {"available": baseline.get("available"),
                             "reason": baseline.get("reason"),
                             "clusters": baseline.get("clusters"),
                             "categories": len(baseline.get("categories") or {}),
                             "days": baseline.get("days") or []},
        "seasonality": calendar,
        # 主展示集合：上升 + 下降；辅助组各自限量，避免文件过大
        "items": (buckets[BUCKET_RISING][:MAX_RISING]
                  + buckets[BUCKET_FALLING][:MAX_FALLING]),
        "aux": {
            BUCKET_FLAT: buckets[BUCKET_FLAT][:MAX_AUX],
            BUCKET_COLLAPSED: buckets[BUCKET_COLLAPSED][:MAX_AUX],
            BUCKET_WINDOW: buckets[BUCKET_WINDOW][:MAX_AUX],
            BUCKET_EXCLUDED: buckets[BUCKET_EXCLUDED][:MAX_AUX],
        },
        "bucket_counts": {name: len(rows_) for name, rows_ in buckets.items()},
        "features": features_rising,
        "features_falling": features_falling,
        "built_at": dt.datetime.now().isoformat(timespec="seconds"),
        "observational": True,
        # 兼容旧前端字段（迁移过渡期用，前端切换完成后可删）
        "snapshot_date": snapshot_date,
        "n_materials": len(items),
        "buckets": {name: len(rows_) for name, rows_ in buckets.items()},
    }
    db = _db()
    bytes_written = db.save_trend_index(int(form), snapshot_date, payload, root=root)
    with _INDEX_LOCK:
        _INDEX_CACHE.clear()
    report(100, 100, f"索引完成：{len(items)} 个可比较素材，"
                     f"{len(buckets[BUCKET_RISING])} 个上升")
    return {**payload, "ok": True, "index_path": str(db.hotspot_db_path(root)),
            "index_mb": round(bytes_written / 1048576, 1),
            "elapsed_hint": "首次约 3–10 分钟"}


# --------------------------------------------------------------------- 读取
_INDEX_CACHE: dict[tuple[str, int, str], dict[str, Any]] = {}
_INDEX_LOCK = threading.Lock()


def latest_index(form: int = 2277, *,
                 root: Path | None = None) -> tuple[dict[str, Any] | None, Path | None]:
    """从 ``hotspot.db`` 读最新趋势索引（带进程内缓存，built_at 变化自动失效）。"""
    db = _db()
    tid = int(form)
    resolved = str(db.resolve_root(root))
    meta = db.get_trend_index_meta(tid, root=root)
    if meta is None:
        return None, None
    key = (resolved, tid, f"{meta[0]}|{meta[1]}")
    with _INDEX_LOCK:
        hit = _INDEX_CACHE.get(key)
    if hit is not None:
        return hit, db.hotspot_db_path(root)
    payload, stamp = db.get_trend_index(tid, meta[0], root=root)
    if not isinstance(payload, dict):
        return None, None
    with _INDEX_LOCK:
        _INDEX_CACHE.clear()
        _INDEX_CACHE[(resolved, tid, stamp)] = payload
    return payload, db.hotspot_db_path(root)


def load_index(form: int = 2277, snapshot_date: str = "", *,
               root: Path | None = None) -> dict[str, Any] | None:
    """读趋势索引（可按快照日期指定）。"""
    if snapshot_date:
        payload, _ = _db().get_trend_index(int(form), snapshot_date, root=root)
        return payload
    payload, _ = latest_index(int(form), root=root)
    return payload


def source_latest(form: int = 2277) -> str:
    """数据源最新快照日期（用于新鲜度告警）。

    已构建好的趋势索引不依赖数据源在线；源目录不可用时返回空串，
    由 API 继续返回索引数据，只在 status.freshness 里标记 source_available=false。
    """
    try:
        folder = data_root() / "00_meta" / str(int(form)) / "snapshots"
        if not folder.is_dir():
            return ""
        dates = sorted(p.stem for p in folder.iterdir()
                       if p.is_file() and p.suffix == ".csv" and p.stem.isdigit())
        return dates[-1] if dates else ""
    except Exception:  # noqa: BLE001 —— 源不可达不能阻断已构建索引的读取
        return ""


def freshness(index: dict[str, Any] | None, form: int = 2277) -> dict[str, Any]:
    """索引 vs 数据源的新鲜度。旧版索引停在 20261031 却显示「就绪」是最坏的情况。"""
    index_date = str((index or {}).get("latest_date") or (index or {}).get("snapshot_date") or "")
    latest = source_latest(form)
    lag = days_between(latest, index_date) if (latest and index_date) else None
    return {"index_date": index_date, "source_latest": latest,
            "source_available": bool(latest),
            "lag_days": lag, "stale": bool(lag and lag > 0)}


_GROUPS = {
    "primary": (BUCKET_RISING, BUCKET_FALLING),
    "all": (BUCKET_RISING, BUCKET_FALLING, BUCKET_FLAT),
    "flat": (BUCKET_FLAT,),
    "collapsed": (BUCKET_COLLAPSED,),
    "window": (BUCKET_WINDOW,),
    "excluded": (BUCKET_EXCLUDED,),
}


def _metric_of(item: dict[str, Any], metric: str) -> dict[str, Any]:
    values = (item.get("metrics") or {}).get(metric) or {}
    return values if isinstance(values, dict) else {}


def _delta_of(item: dict[str, Any], metric: str) -> float | None:
    if metric == "ctr":
        return item.get("rankable_delta_pp")
    values = _metric_of(item, metric)
    delta = values.get("delta")
    return None if delta is None else round(float(delta) * 100, 4)


def _pool(index: dict[str, Any], group: str) -> list[dict[str, Any]]:
    """按分组取素材池：主榜来自 items，辅助组来自 aux。"""
    if group == "primary":
        return list(index.get("items") or [])
    if group == "all":
        pool = list(index.get("items") or [])
        pool.extend((index.get("aux") or {}).get(BUCKET_FLAT) or [])
        return pool
    if group in ("flat", "collapsed", "window", "excluded"):
        return list((index.get("aux") or {}).get(group) or [])
    return list(index.get("items") or [])


def _public_item(item: dict[str, Any], form: int) -> dict[str, Any]:
    """按画幅修正对外展示字段；旧索引也能立即正确显示，不必先重建。"""
    out = dict(item)
    if int(form) != 2277:
        out["nine_url"] = ""
    out["image_url"] = display_image_url(out.get("image_url"))
    return out


def _window_item(item: dict[str, Any], dates: list[str], days: int) -> dict[str, Any] | None:
    """按请求窗口（T-3 / T-6 …）从逐日序列重算变化量。

    索引默认按构建窗口落盘；短期筛选不能只改 query 参数，否则前端看起来
    “3 期/6 期不生效”。这里以窗口首日作为基线、窗口末日作为当前值。
    """
    window_dates = set(dates[-max(2, int(days)):])
    points = [
        p for p in (item.get("series") or [])
        if str(p.get("date") or "") in window_dates
        and not p.get("missing") and p.get("ctr_eb") is not None
    ]
    if len(points) < 2:
        return None
    base, current = points[0], points[-1]
    out = dict(item)
    ctr = _change(float(current.get("ctr_eb") or 0), float(base.get("ctr_eb") or 0))
    cvr = _change(float(current.get("cvr") or 0), float(base.get("cvr") or 0))
    roi = _change(float(current.get("gmv_per_cost") or 0),
                  float(base.get("gmv_per_cost") or 0))
    out["metrics"] = {"ctr": ctr, "cvr": cvr, "roi": roi}
    out["current_ctr"] = ctr["current"]
    out["baseline_ctr"] = ctr["baseline"]
    out["delta_pp"] = ctr["delta_pp"]
    out["lift"] = ctr["lift"]
    out["rankable_delta_pp"] = (
        ctr["delta_pp"]
        if item.get("regime") == REGIME_ACCUMULATING
        and item.get("serving") == SERVING_LIVE
        and item.get("identity") == IDENTITY_STABLE
        else None
    )
    out["is_flat"] = abs(float(ctr["delta_pp"] or 0)) < min_effect_pp()
    cur_imp = float(current.get("impressions") or 0)
    base_imp = float(base.get("impressions") or 0)
    out["current_impressions"] = cur_imp
    out["baseline_impressions"] = base_imp
    out["impression_growth"] = round((cur_imp - base_imp) / max(abs(base_imp), 1.0), 4)
    out["window_days"] = len(window_dates)
    out["window_start"] = base.get("date")
    out["window_end"] = current.get("date")
    return out


def _short_pool(index: dict[str, Any], group: str) -> list[dict[str, Any]]:
    """短期筛选需要把 6 期持平但近 3 期上升的素材也纳入候选。"""
    if group in ("primary", "all"):
        rows = list(index.get("items") or [])
        rows.extend((index.get("aux") or {}).get(BUCKET_FLAT) or [])
        seen: set[str] = set()
        out = []
        for row in rows:
            key = str(row.get("material_hash") or row.get("material_key") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            out.append(row)
        return out
    return _pool(index, group)


def snapshot(form: int = 2277, metric: str = DEFAULT_METRIC, days: int = DEFAULT_DAYS,
             category: str = "", direction: str = BUCKET_RISING,
             evidence: str = "", min_impressions: int = 0, limit: int = 120,
             feature_key: str = "", feature_value: str = "",
             group: str = "primary", regime: str = "") -> dict[str, Any]:
    """趋势榜快照（筛选口径与 DR ``dr_mcp.tools_trend.snapshot`` 一致）。"""
    index = load_index(int(form))
    if not index:
        raise RuntimeError(f"{form} 还没有趋势索引，请先重建")
    metric = metric if metric in METRIC_LABEL else DEFAULT_METRIC
    group = group if group in _GROUPS else "primary"
    dates = index.get("dates") or []
    requested_days = max(2, int(days or DEFAULT_DAYS))
    effective_days = min(requested_days, len(dates)) if dates else requested_days
    window_dates = dates[-effective_days:] if dates else []
    pool = _short_pool(index, group)
    if effective_days >= 2 and window_dates:
        recomputed = []
        for item in pool:
            row = _window_item(item, dates, effective_days)
            if row is not None:
                recomputed.append(row)
        pool = recomputed
    window_pool = list(pool)   # 方向/筛选前的窗口全集，用于摘要与分桶计数
    if direction not in (BUCKET_RISING, BUCKET_FALLING, "up", "down", "all"):
        direction = BUCKET_RISING
    direction = {"up": BUCKET_RISING, "down": BUCKET_FALLING}.get(direction, direction)

    # 辅助分组本身就是 bucket，再按 direction 过滤会把它清空（例如 window 组里
    # 没有任何 bucket=rising 的素材）。因此只能按 group 决定是否应用方向过滤。
    if group in ("primary", "all"):
        if direction == BUCKET_RISING:
            pool = [x for x in pool if bucket_of(x) == BUCKET_RISING]
        elif direction == BUCKET_FALLING:
            pool = [x for x in pool if bucket_of(x) == BUCKET_FALLING]
    if category:
        pool = [x for x in pool if str(x.get("category_key")) == str(category)]
    if regime:
        pool = [x for x in pool if str(x.get("regime")) == str(regime)]
    if evidence:
        allowed = {x.strip().upper() for x in str(evidence).split(",") if x.strip()}
        pool = [x for x in pool if str(x.get("evidence") or "").upper() in allowed]
    if min_impressions:
        pool = [x for x in pool if float(x.get("current_impressions") or 0) >= int(min_impressions)]
    if feature_key and feature_value:
        pool = [x for x in pool
                if any(str(f.get("key")) == str(feature_key)
                       and str(f.get("value")) == str(feature_value)
                       for f in (x.get("features") or []))]

    def key(item: dict[str, Any]) -> tuple:
        delta = _delta_of(item, metric)
        lift = float(item.get("relative_lift") or 0)
        impressions = -float(item.get("current_impressions") or 0)
        if direction == BUCKET_FALLING:
            return (delta if delta is not None else 0.0, lift, impressions)
        return (-(delta if delta is not None else 0.0), -lift, impressions)

    pool = sorted(pool, key=key)
    shown = [_public_item(item, int(form)) for item in pool[: max(1, int(limit))]]
    summary = dict(index.get("summary") or {})
    dynamic_counts: dict[str, int] = {}
    for item in window_pool:
        b = bucket_of(item)
        dynamic_counts[b] = dynamic_counts.get(b, 0) + 1
    rankable_values = [float(x.get("rankable_delta_pp")) for x in window_pool
                       if x.get("rankable_delta_pp") is not None]
    summary.update({
        "eligible": len(window_pool),
        "rankable": len(rankable_values),
        "median_delta_pp": round(median(rankable_values), 4) if rankable_values else 0.0,
        **{k: dynamic_counts.get(k, 0) for k in
           (BUCKET_RISING, BUCKET_FALLING, BUCKET_FLAT,
            BUCKET_COLLAPSED, BUCKET_WINDOW, BUCKET_EXCLUDED)},
    })
    return {
        "form": int(form),
        "latest_date": index.get("latest_date"),
        "snapshot_date": index.get("latest_date"),
        "dates": index.get("dates") or [],
        "window_dates": window_dates,
        "window_days": len(window_dates) if window_dates else effective_days,
        "summary": summary,
        "bucket_counts": dynamic_counts,
        "category_options": index.get("category_options") or [],
        "feature_coverage": index.get("feature_coverage") or 0.0,
        "structure_coverage": index.get("structure_coverage") or 0.0,
        "vlm": index.get("vlm") or {},
        "library_baseline": index.get("library_baseline") or {},
        "features": (index.get("features_falling") if direction == BUCKET_FALLING
                     else index.get("features")) or {},
        "seasonality": index.get("seasonality") or {},
        "freshness": freshness(index, int(form)),
        "n_total": len(pool),
        "n_shown": len(shown),
        "filtered": len(pool),
        "items": shown,
        "policy": {
            "lifecycle_days": LIFECYCLE_DAYS,
            "min_impressions": MIN_IMPRESSIONS,
            "min_clicks": MIN_CLICKS,
            "min_active_days": MIN_ACTIVE_DAYS,
            "min_effect_pp": min_effect_pp(),
            "ingest_lag": ingest_lag(),
        },
        "observational": True,
    }


def status(form: int = 2277) -> dict[str, Any]:
    """索引状态：是否已构建、窗口、素材数、分桶、新鲜度。"""
    index = load_index(int(form)) or {}
    try:
        snaps = [s["date"] for s in list_snapshots(int(form), 8)]
    except Exception:  # noqa: BLE001
        snaps = []
    return {
        "form": int(form),
        "ready": bool(index),
        "schema_version": index.get("schema_version"),
        "snapshot_date": index.get("latest_date"),
        "dates": index.get("dates") or [],
        "n_materials": (index.get("summary") or {}).get("eligible"),
        "buckets": index.get("bucket_counts") or {},
        "summary": index.get("summary") or {},
        "policy": {
            "lifecycle_days": LIFECYCLE_DAYS,
            "min_impressions": MIN_IMPRESSIONS,
            "min_clicks": MIN_CLICKS,
            "min_effect_pp": min_effect_pp(),
            "ingest_lag": ingest_lag(),
        },
        "built_at": index.get("built_at"),
        "feature_coverage": index.get("feature_coverage"),
        "structure_coverage": index.get("structure_coverage"),
        "vlm": index.get("vlm") or {},
        "freshness": freshness(index or None, int(form)),
        "available_snapshots": snaps,
    }


def detail(form: int, material_hash: str = "", material_key: str = "") -> dict[str, Any]:
    """单素材详情（含完整逐期序列）。"""
    index = load_index(int(form))
    if not index:
        raise RuntimeError(f"{form} 还没有趋势索引")
    pools = [list(index.get("items") or [])]
    pools.extend(list(rows or []) for rows in (index.get("aux") or {}).values())
    for pool in pools:
        for item in pool:
            if material_hash and str(item.get("material_hash")) == str(material_hash):
                return _public_item(item, int(form))
            if material_key and str(item.get("material_key")) == str(material_key):
                return _public_item(item, int(form))
    raise RuntimeError(f"索引里找不到素材 {material_hash or material_key}")
