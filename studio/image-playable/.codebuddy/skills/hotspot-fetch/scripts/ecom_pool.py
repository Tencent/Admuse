"""爆款图片（电商参考图）：按平台采集热门商品图，做版式参考。

作用
----
给创意制作提供「真实投放素材的版式参考」：主图构图、卖点排版、配色。
**不进入热点判定、不进 Forge、不写正式库**——它只是参考图源。

三平台口径（对齐 DR ``dr_mcp/ecom``）
------------------------------------
``amazon``  Amazon Best Sellers 20 个类目，每类抓约 16–30 条（无凭据）
``taobao``  / ``jd``  经麦收聚合接口（``sourceType=1/2``），28 个关键词 × 2 页

取样纪律：跨类目**轮转**（``round_robin``），单组上限 6 条，避免一个类目霸榜。
数量口径：``top=100`` 表示三平台合计最多 100 条，与 DR 的「三平台各 top100」
一致（单平台 top100 时，三平台合计 300 条）。

数据落盘
--------
``<root>/evaluations/ecom_daily/<date>/
    <platform>.jsonl        每行一个商品（DR 事件合约）
    images/<platform>/*.jpg 本地图片字节
    manifest.json           本次采集汇总
    progress.json           采集进度（前端轮询）``

纪律
----
- 只做参考：素材版权归属原平台，对外投放前必须换成自有/授权素材。
- 采集失败要如实标 ``degraded``，不静默返回空当成功。
- 图片下载失败单独计数，不因此丢掉整条记录。
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import html
import io
import json
import os
import sys
import random
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable

PLATFORMS = ("amazon", "taobao", "jd")
PLATFORM_LABEL = {"amazon": "Amazon", "taobao": "淘宝/天猫", "jd": "京东"}
SOURCE_PREFIX = "ecom:"

#: 缓存有效期：与 DR 的 6 小时 TTL 一致
CACHE_SECONDS = 6 * 3600
#: 图片保留天数
IMAGE_KEEP_DAYS = 7
#: 卡片缩略图最长边。220px 格子在常见高分屏上约需 440–640px，不放大原图。
THUMB_MAX_EDGE = 640
THUMB_JPEG_QUALITY = 82
_THUMB_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
# 爆款图片列表的进程内缓存：(date, version) -> 已投影的卡片快照。
_CARD_MEM: dict[tuple[str, str], dict] = {}
_CARD_LOCK = threading.Lock()

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
AMZ_HEADERS = {
    "User-Agent": UA,
    "Accept-Language": "en-US,en;q=0.9",
    "Cookie": "i18n-prefs=USD; lc-main=en_US",
}
IMG_HEADERS = {"User-Agent": UA, "Referer": "https://www.amazon.com/"}

MAISHOU_URL = "https://appapi.maishou88.com/api/v1/homepage/searchList"
MS_HEADERS = {
    "Accept": "application/json",
    "Referer": "https://hnbc018.kuaizhan.com/",
    "User-Agent": "MaiShouApp/3.7.7 (iPhone; iOS 26.3; Scale/3.00)",
    "version": "3.7.7.2",
    "Content-Type": "application/x-www-form-urlencoded",
}

#: Amazon 热门类目（共 20 组）
AMZ_CATEGORIES = [
    ("beauty", "美妆个护"), ("electronics", "电子产品"), ("home-garden", "家居园艺"),
    ("kitchen", "厨房"), ("fashion", "服饰"), ("sports-and-outdoors", "运动户外"),
    ("toys-and-games", "玩具游戏"), ("pet-supplies", "宠物"), ("office-products", "办公"),
    ("automotive", "汽车用品"), ("grocery", "食品杂货"), ("hpc", "健康个护"),
    ("industrial", "工业品"), ("luggage", "箱包"), ("musical-instruments", "乐器"),
    ("appliances", "家用电器"), ("baby-products", "母婴"), ("arts-crafts", "手工艺"),
    ("lawn-garden", "花园"), ("tools", "工具"),
]

TAOBAO_KEYWORDS = [
    "连衣裙", "卫衣", "牛仔裤", "羽绒服", "男士外套", "运动鞋", "帆布鞋", "双肩包",
    "口红", "面霜", "面膜", "洗发水", "蓝牙耳机", "充电宝", "机械键盘", "空气炸锅",
    "电饭煲", "加湿器", "四件套", "收纳箱", "保温杯", "瑜伽垫", "猫粮", "纸尿裤",
    "零食大礼包", "坚果", "电动牙刷", "显示器",
]
JD_KEYWORDS = [
    "连衣裙", "卫衣", "冲锋衣", "牛仔裤", "运动鞋", "跑步鞋", "双肩包", "行李箱",
    "面霜", "面膜", "洗发水", "电动牙刷", "蓝牙耳机", "充电宝", "机械键盘", "显示器",
    "空气炸锅", "电饭煲", "加湿器", "四件套", "收纳箱", "保温杯", "瑜伽垫", "猫粮",
    "纸尿裤", "零食大礼包", "坚果", "台灯",
]

Progress = Callable[[float, str], None]


# --------------------------------------------------------------------- 路径
def platform_root() -> Path:
    """写入根：统一走 datalink 配置（前端可改），不再各写一份环境变量解析。"""
    return _datalink().platform_root()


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


_DB = None


def _datalink():
    """懒加载 datalink 模块（脚本目录不是包，按文件路径加载）。"""
    global _DATALINK
    if _DATALINK is not None:
        return _DATALINK
    import importlib.util
    cached = sys.modules.get("datalink")
    if cached is not None and hasattr(cached, "platform_root"):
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


# --------------------------------------------------------------------- 网络
class EcomNetworkError(RuntimeError):
    """外部接口不可用；由调用方降级，不向上冒泡成 500。"""


def _fetch(url: str, *, headers: dict | None = None, data: bytes | None = None,
           timeout: int = 35, retries: int = 2, backoff: float = 1.5) -> bytes | None:
    """带重试的请求；失败返回 None（调用方记 degraded，不抛异常）。"""
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": UA})
            raw = urllib.request.urlopen(req, timeout=timeout).read()
            try:
                return gzip.decompress(raw)
            except OSError:
                return raw
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            if attempt >= retries:
                return None
            time.sleep(backoff * (attempt + 1) + random.random() * 0.4)
    return None


def _text(url: str, headers: dict | None = None, timeout: int = 35,
          retries: int = 2) -> str:
    raw = _fetch(url, headers=headers, timeout=timeout, retries=retries)
    return raw.decode("utf-8", "replace") if raw else ""


def _post_form(url: str, body: str, headers: dict | None = None,
               timeout: int = 30, retries: int = 2) -> bytes | None:
    return _fetch(url, headers=headers, data=body.encode("utf-8"),
                  timeout=timeout, retries=retries, backoff=1.2)


# --------------------------------------------------------------------- Amazon
def _clean(text: str | None) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def _amz_blocks(page: str) -> list[str]:
    return re.findall(r'id="gridItemRoot".*?(?=id="gridItemRoot"|$)', page, re.S)


def parse_amazon_page(page: str, group: str, limit: int = 30) -> list[dict]:
    """解析 Amazon Best Sellers 页面（与 DR ``parse_page`` 同口径）。"""
    rows: list[dict] = []
    for index, block in enumerate(_amz_blocks(page)[:limit], 1):
        asin = re.search(r"/dp/([A-Z0-9]{10})", block)
        title = re.search(r'<div class="_cDEzb_p13n-sc-css-line-clamp[^"]*"[^>]*>([^<]{5,200})<',
                          block)
        alt = re.search(r'alt="([^"]{10,200})"', block)
        image = re.search(r'(https://images-na\.ssl-images-amazon\.com/images/I/[^"\']+?\.jpg)',
                          block)
        price = re.search(r'<span class="_cDEzb_p13n-sc-price_[^"]*">([^<]+)<', block)
        if not (asin and image):
            continue
        rows.append({
            "platform": "amazon",
            "group": group,
            "rank": index,
            "id": asin.group(1),
            "title": _clean(title.group(1) if title else alt.group(1) if alt else asin.group(1))[:120],
            "price": _clean(price.group(1)) if price else "",
            "sales": "",
            "sale_num": 0.0,
            "shop": "",
            "basis": "bsr_rank",
            "hot_score": round(max(0.0, 1 - (index - 1) / 20), 3),
            "url": f"https://www.amazon.com/dp/{asin.group(1)}",
            "image_url": re.sub(r"\._[A-Z0-9,_]+_\.jpg$", "._AC_UL600_.jpg", image.group(1)),
        })
    return rows


def amazon_pool(progress: Progress | None = None) -> tuple[OrderedDict[str, list[dict]], list[str]]:
    """20 个类目逐个抓；单类目失败标 degraded，不阻断整体。"""
    groups: OrderedDict[str, list[dict]] = OrderedDict()
    degraded: list[str] = []
    total = len(AMZ_CATEGORIES)
    for pos, (slug, label) in enumerate(AMZ_CATEGORIES, 1):
        if progress:
            progress((pos - 1) / total, f"Amazon：采集 {label}")
        page = ""
        for attempt in range(3):
            page = _text(f"https://www.amazon.com/gp/bestsellers/{slug}/",
                         headers=AMZ_HEADERS, timeout=35, retries=1)
            if len(_amz_blocks(page)) >= 5:
                break
            time.sleep(2.0 + attempt)
        rows = parse_amazon_page(page, label) if page else []
        if rows:
            groups[label] = rows
        else:
            degraded.append(slug)
        time.sleep(0.6)
    if progress:
        progress(1.0, f"Amazon：{len(groups)} 个类目有商品")
    return groups, degraded


# --------------------------------------------------------------------- 淘宝 / 京东
def parse_sales(value: object) -> float:
    text = str(value or "").strip().lower().replace("+", "").replace(",", "")
    match = re.match(r"^([\d.]+)\s*(万|w)?$", text)
    if not match:
        return 0.0
    number = float(match.group(1))
    return number * 10000 if match.group(2) else number


def _product_url(platform: str, goods_id: str, title: str, click_url: str) -> str:
    if click_url:
        return click_url
    if goods_id.isdigit():
        return (f"https://item.taobao.com/item.htm?id={goods_id}"
                if platform == "taobao" else f"https://item.jd.com/{goods_id}.html")
    host = ("https://s.taobao.com/search?q=" if platform == "taobao"
            else "https://search.jd.com/Search?keyword=")
    return host + urllib.parse.quote(title[:40])


def _proxy_search(source_type: int, keyword: str, page: int) -> list[dict]:
    """可选代理降级；只有配置了环境变量才走。"""
    url = (os.environ.get("DR_ECOM_PROXY_URL") or "").strip()
    token = (os.environ.get("DR_ECOM_PROXY_TOKEN") or "").strip()
    if not url or not token:
        return []
    body = json.dumps({
        "tool": "search_standard",
        "arguments": {"keyword": keyword, "page": page, "sourceType": source_type},
    })
    raw = _post_form(url, body, headers={"Content-Type": "application/json",
                                         "X-Proxy-Token": token,
                                         "Accept": "application/json"},
                     timeout=30, retries=1)
    if not raw:
        return []
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    data = payload.get("data") or payload.get("result") or []
    return data if isinstance(data, list) else []


def _maishou_page(source_type: int, keyword: str, page: int) -> list[dict]:
    openid = (os.environ.get("MAISHOU_OPENID") or "").strip()
    if not openid:
        return _proxy_search(source_type, keyword, page)
    headers = {**MS_HEADERS, "openid": openid}
    body = urllib.parse.urlencode({
        "isCoupon": 0, "keyword": keyword, "openid": openid, "order": "desc",
        "page": page, "pddListId": "", "sort": "", "sourceType": str(source_type),
        "user_id": "",
    })
    raw = _post_form(MAISHOU_URL, body, headers=headers, timeout=30, retries=2)
    if not raw:
        return _proxy_search(source_type, keyword, page)
    try:
        return json.loads(raw.decode("utf-8-sig")).get("data") or []
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _proxy_search(source_type, keyword, page)


def maishou_pool(source_type: int, platform: str, keywords: list[str], pages: int = 2,
                 progress: Progress | None = None) -> tuple[OrderedDict[str, list[dict]], list[str]]:
    groups: OrderedDict[str, list[dict]] = OrderedDict()
    degraded: list[str] = []
    total = max(1, len(keywords))
    for pos, keyword in enumerate(keywords, 1):
        if progress:
            progress((pos - 1) / total, f"{PLATFORM_LABEL[platform]}：采集 {keyword}")
        rows: list[dict] = []
        seen: set[str] = set()
        for page in range(1, max(1, pages) + 1):
            for item in _maishou_page(source_type, keyword, page):
                goods_id = str(item.get("goodsId") or "")
                image = str(item.get("picUrl") or "")
                if not goods_id or not image or goods_id in seen:
                    continue
                seen.add(goods_id)
                title = str(item.get("title") or "").strip()[:120]
                rows.append({
                    "platform": platform,
                    "group": keyword,
                    "id": goods_id,
                    "title": title,
                    "price": str(item.get("actualPrice") or ""),
                    "sales": str(item.get("monthSales") or ""),
                    "sale_num": parse_sales(item.get("monthSales")),
                    "shop": str(item.get("shopName") or ""),
                    "basis": "month_sales",
                    "url": _product_url(platform, goods_id, title,
                                        str(item.get("clickUrl") or item.get("click_url") or "")),
                    "image_url": image,
                })
            time.sleep(0.35)
        rows = [row for row in rows if row["sale_num"] > 0]
        rows.sort(key=lambda row: -row["sale_num"])
        if rows:
            for index, row in enumerate(rows, 1):
                row["rank"] = index
                row["hot_score"] = round(1 - (index - 1) / max(len(rows), 1), 3)
            groups[keyword] = rows
        else:
            degraded.append(keyword)
        time.sleep(0.2)
    if progress:
        progress(1.0, f"{PLATFORM_LABEL[platform]}：{len(groups)} 个关键词有商品")
    return groups, degraded


# --------------------------------------------------------------------- 取样
def round_robin(groups: OrderedDict[str, list[dict]], total: int = 100,
                per_group_cap: int = 6) -> list[dict]:
    """跨组轮转取样（与 DR ``diversity.round_robin`` 同算法）。"""
    picked: list[dict] = []
    seen_ids: set[str] = set()
    pointers = {group: 0 for group in groups}
    counts = {group: 0 for group in groups}
    total = max(1, int(total))
    cap = max(1, int(per_group_cap))
    while len(picked) < total:
        advanced = False
        for group, rows in groups.items():
            if counts[group] >= cap:
                continue
            while pointers[group] < len(rows):
                row = rows[pointers[group]]
                pointers[group] += 1
                item_id = str(row.get("id") or "")
                if not item_id or item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                picked.append(row)
                counts[group] += 1
                advanced = True
                break
            if len(picked) >= total:
                break
        if not advanced:
            break
    return picked


def coverage(rows: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        group = str(row.get("group") or "")
        key = f"{row.get('source_platform') or row.get('platform') or 'unknown'}|{group}"
        counts[key] = counts.get(key, 0) + 1
    return {
        "groups": len(counts),
        "max_per_group": max(counts.values()) if counts else 0,
        "by_group": counts,
    }


# --------------------------------------------------------------------- 图片（存 cache.db ecom_images BLOB）
def image_ext(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    if raw[:2] == b"\xff\xd8":
        return ".jpg"
    return ""


def _ext_content_type(ext: str) -> str:
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    return "image/jpeg"


def thumbnail_path(date: str, platform: str, rel: str, *,
                   root: Path | None = None) -> Path | None:
    """缩略图文件路径。日期、平台、文件名都收紧，避免写到目录外。"""
    db = _db()
    day = db.norm_day(date)
    plat = str(platform or "").strip()
    key = db.normalize_image_key(rel)
    filename = f"{Path(key).stem}.jpg" if key else ""
    if (len(day) != 8 or not day.isdigit() or plat not in PLATFORMS
            or not _THUMB_KEY_RE.fullmatch(key) or not _THUMB_KEY_RE.fullmatch(filename)):
        return None
    base = (db.db_root(root) / "ecom_thumbs" / day / plat).resolve()
    path = (base / filename).resolve()
    if path.parent != base:
        return None
    return path


def make_thumbnail(raw: bytes) -> bytes:
    """把商品原图压成卡片用 JPEG。已小于最长边的图只重编码，不放大。"""
    from PIL import Image

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, (255, 255, 255))
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            im = canvas
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((THUMB_MAX_EDGE, THUMB_MAX_EDGE), resample)
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=THUMB_JPEG_QUALITY, optimize=True)
        return out.getvalue()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def store_thumbnail(date: str, platform: str, rel: str, raw: bytes, *,
                    root: Path | None = None) -> Path | None:
    """由原图字节写出缩略图文件。失败时不写文件。"""
    path = thumbnail_path(date, platform, rel, root=root)
    if path is None or not raw:
        return None
    _write_atomic(path, make_thumbnail(raw))
    return path


def ensure_thumbnail(date: str, platform: str, rel: str, *,
                     root: Path | None = None) -> tuple[bytes, str] | None:
    """读取缩略图；没有文件时从 cache.db 的原图现生成并留下。"""
    path = thumbnail_path(date, platform, rel, root=root)
    if path is not None and path.is_file():
        data = path.read_bytes()
        if data:
            return data, "image/jpeg"
    found = image_blob(date, platform, rel, root=root)
    if found is None:
        return None
    raw, content_type = found
    try:
        thumb = make_thumbnail(raw)
    except Exception:  # noqa: BLE001 —— 缺 Pillow 或坏图时卡片仍能显示原图
        return raw, content_type
    if path is not None:
        try:
            _write_atomic(path, thumb)
        except OSError:
            pass
    return thumb, "image/jpeg"


def download_one(url: str, platform: str, key: str,
                 timeout: int = 35) -> dict:
    """拉取单张商品图并返回内存字节，由调用方统一写入 ``cache.db``。"""
    target_url = str(url or "").strip()
    if target_url.startswith("//"):
        target_url = "https:" + target_url
    if not target_url.startswith("http"):
        return {"file": "", "error": "invalid_url", "bytes": 0, "data": b"", "content_type": ""}
    last = ""
    for attempt in range(3):
        raw = _fetch(target_url, headers=IMG_HEADERS, timeout=timeout, retries=1)
        if raw:
            ext = image_ext(raw)
            if len(raw) < 3000:
                last = "too_small"
            elif not ext:
                last = "not_image"
            else:
                name = hashlib.md5(f"{key}|{target_url}".encode()).hexdigest()[:16] + ext
                return {
                    "file": name,
                    "error": "",
                    "bytes": len(raw),
                    "data": raw,
                    "content_type": _ext_content_type(ext),
                }
        else:
            last = "fetch_failed"
        if attempt < 2:
            time.sleep(1.0 + attempt)
    return {"file": "", "error": last or "download_failed", "bytes": 0, "data": b"", "content_type": ""}


def download_all(rows: list[dict], date: str, platform: str,
                 progress: Callable[[int, int], None] | None = None,
                 max_workers: int = 6,
                 root: Path | None = None) -> dict[str, dict]:
    """并发下载商品图并批量存入 ``cache.db`` 的 ``ecom_images`` 表；返回 ``id → {file,...}``。"""
    results: dict[str, dict] = {}
    blobs: list[tuple[str, str, bytes]] = []
    total = len(rows)
    done = 0
    if not total:
        return results
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, total))) as pool:
        futures = {
            pool.submit(download_one, str(row.get("image_url") or ""), platform,
                        f"{row.get('id')}|{row.get('image_url')}"): row
            for row in rows
        }
        for future in as_completed(futures):
            row = futures[future]
            try:
                item = future.result()
            except Exception as exc:  # noqa: BLE001 —— 单图失败不阻塞整批
                item = {"file": "", "error": type(exc).__name__, "bytes": 0, "data": b"", "content_type": ""}
            if item.get("file") and item.get("data"):
                blobs.append((str(item["file"]), str(item.get("content_type") or "image/jpeg"), bytes(item["data"])))
            results[str(row.get("id") or "")] = {
                "file": item.get("file") or "",
                "error": item.get("error") or "",
                "bytes": int(item.get("bytes") or 0),
            }
            done += 1
            if progress and (done % 5 == 0 or done == total):
                progress(done, total)
    if blobs:
        _db().save_ecom_images_batch(date, platform, blobs, root=root)
        for key, _ctype, blob in blobs:
            try:
                store_thumbnail(date, platform, key, blob, root=root)
            except Exception:  # noqa: BLE001 —— 缩略图失败不丢原图
                continue
    return results


def cleanup(root: Path | None = None, keep_days: int = IMAGE_KEEP_DAYS) -> int:
    """清理过期日期的 SQLite 爆款商品记录与图片 BLOB（至少保留最新一天）。"""
    db = _db()
    resolved = db.resolve_root(root)
    all_dates = sorted(db.list_ecom_dates(limit=365, root=resolved))
    if len(all_dates) <= max(1, int(keep_days)):
        return 0
    doomed = all_dates[:-max(1, int(keep_days))]
    if not doomed:
        return 0
    hconn = db.connect_hotspot(resolved)
    with db.tx(hconn):
        for d in doomed:
            hconn.execute("DELETE FROM ecom_days WHERE date = ?", (d,))
            hconn.execute("DELETE FROM ecom_items WHERE date = ?", (d,))
            hconn.execute("DELETE FROM kv_config WHERE key = ?", (f"ecom_progress:{d}",))
    if db.cache_db_path(resolved).is_file():
        cconn = db.connect_cache(resolved)
        with db.tx(cconn):
            for d in doomed:
                cconn.execute("DELETE FROM ecom_images WHERE date = ?", (d,))
    thumb_root = db.db_root(resolved) / "ecom_thumbs"
    card_root = db.db_root(resolved) / "ecom_cards"
    doomed_set = set(doomed)
    for d in doomed:
        if len(d) == 8 and d.isdigit():
            shutil.rmtree(thumb_root / d, ignore_errors=True)
            try:
                (card_root / f"{d}.json").unlink(missing_ok=True)
            except OSError:
                pass
    with _CARD_LOCK:
        for key in list(_CARD_MEM):
            if key[0] in doomed_set:
                _CARD_MEM.pop(key, None)
    return len(doomed)


# --------------------------------------------------------------------- 事件合约
def _safe_id(platform: str, goods_id: str) -> str:
    token = re.sub(r"[^A-Za-z0-9_-]", "", goods_id or "")
    if not token:
        token = hashlib.sha1(f"{platform}:{goods_id}".encode()).hexdigest()[:12]
    return f"ecom-{platform}-{token[:48]}"


def _window(date: str) -> list[str]:
    try:
        start = dt.datetime.strptime(date, "%Y%m%d")
    except ValueError:
        start = dt.datetime.now()
    return [date, (start + dt.timedelta(days=7)).strftime("%Y%m%d")]


def _heat(row: dict) -> float:
    if row.get("platform") == "amazon":
        return float(row.get("hot_score") or 0) * 100
    return float(row.get("sale_num") or 0)


def build_events(platform: str, rows: Iterable[dict], date: str,
                 downloaded: dict[str, dict]) -> list[dict]:
    """商品 → 与热点快照兼容的只读事件（与 DR ``ecom.normalize.build_events`` 同口径）。"""
    usable = [row for row in rows if (downloaded.get(str(row.get("id"))) or {}).get("file")]
    ranked = sorted(usable, key=lambda row: -_heat(row))
    total = max(1, len(ranked))
    events: list[dict] = []
    used_ids: set[str] = set()
    for index, row in enumerate(ranked):
        goods_id = str(row.get("id") or "")
        image = downloaded.get(goods_id) or {}
        event_id = _safe_id(platform, goods_id)
        if event_id in used_ids:
            continue
        used_ids.add(event_id)
        sales = row.get("sales") or ""
        rank = int(row.get("rank") or index + 1)
        summary = " | ".join(filter(None, [
            str(row.get("group") or ""),
            f"月销 {sales}" if sales else f"榜单 #{rank}",
            str(row.get("shop") or "")[:40],
        ]))[:180]
        events.append({
            "event_id": event_id,
            "signal_id": event_id,
            "title": str(row.get("title") or goods_id)[:120],
            "summary": summary,
            "url": str(row.get("url") or ""),
            "event_time": date,
            "valid_window": _window(date),
            "political_figure_involved": 0,
            "heat": round(_heat(row), 2),
            "heat_percentile": round((total - index) / total, 4),
            "source": f"ecom:{platform}",
            "source_platform": platform,
            "group": str(row.get("group") or ""),
            "rank": rank,
            "images": [{
                "url": f"images/{platform}/{image['file']}",
                "origin": str(row.get("image_url") or ""),
                "w": 0, "h": 0, "role": "main",
            }],
            "item_meta": {
                "rank": rank,
                "month_sales": row.get("sale_num") or 0,
                "sales_text": sales,
                "price": str(row.get("price") or ""),
                "goods_id": goods_id,
                "shop": str(row.get("shop") or ""),
            },
            "category_hint": str(row.get("group") or ""),
            "rights": "reference_only",
        })
    return events


# --------------------------------------------------------------------- 采集主流程
def _manifest(date: str, *, root: Path | None = None) -> dict[str, Any]:
    return _db().get_ecom_manifest(date, root=root)


def _fresh(date: str, platforms: list[str], *, root: Path | None = None) -> bool:
    db = _db()
    manifest = _manifest(date, root=root)
    generated = float(manifest.get("generated_ts") or 0)
    if not generated or time.time() - generated > CACHE_SECONDS:
        return False
    return all(db.has_ecom_platform_items(date, name, root=root) for name in platforms)


def _platforms(platform: str) -> list[str]:
    value = str(platform or "all")
    if value in ("", "all"):
        return list(PLATFORMS)
    if value not in PLATFORMS:
        raise ValueError(f"不支持的平台 {platform}，可选 ['all', *{list(PLATFORMS)}]")
    return [value]


def _collect_platform(platform: str, top: int, cap: int, keywords: str,
                      date: str, progress: Progress | None, *,
                      root: Path | None = None) -> tuple[list[dict], dict]:
    degraded: list[str] = []
    if platform == "amazon":
        groups, degraded = amazon_pool(progress)
    else:
        source_type = 1 if platform == "taobao" else 2
        words = [w.strip() for w in keywords.split(",") if w.strip()] if keywords else (
            TAOBAO_KEYWORDS if platform == "taobao" else JD_KEYWORDS)
        groups, degraded = maishou_pool(source_type, platform, words, progress=progress)

    selected = round_robin(groups, int(top), int(cap))
    if not selected:
        return [], {"platform": platform, "n_items": 0, "n_images": 0,
                    "n_failed": 0, "degraded": degraded,
                    "coverage": {"groups": 0, "max_per_group": 0}}

    def download_progress(done: int, total: int) -> None:
        if progress:
            progress(0.55 + 0.4 * (done / max(total, 1)),
                     f"{PLATFORM_LABEL[platform]}：下载图片 {done}/{total}")

    images = download_all(selected, date, platform, download_progress, root=root)
    events = build_events(platform, selected, date, images)
    _db().replace_ecom_items(date, platform, events, root=root)
    failed = sum(1 for image in images.values() if not image.get("file"))
    return events, {
        "platform": platform,
        "n_items": len(events),
        "n_images": sum(1 for row in events if row["images"]),
        "n_failed": failed,
        "degraded": degraded,
        "coverage": coverage(events),
    }


def collect_all(platform: str = "all", top: int = 100, per_group_cap: int = 6,
                keywords: str = "", force: bool = False, date: str = "",
                progress: Progress | None = None,
                root: Path | None = None) -> dict[str, Any]:
    """同步采集入口：前端「采集」按钮与例行任务共用（数据写入 hotspot.db + cache.db）。"""
    db = _db()
    date = str(date or dt.date.today().strftime("%Y%m%d")).replace("-", "")
    platforms = _platforms(platform)
    started = time.time()
    progress = progress or (lambda *_args: None)

    def report(status: str, percent: float, stage: str, **extra: Any) -> None:
        db.set_ecom_progress(date, {
            "date": date, "status": status,
            "percent": round(max(0.0, min(100.0, percent * 100)), 1),
            "stage": stage, "elapsed_s": round(time.time() - started, 1),
            "platforms": platforms, **extra,
        }, root=root)
        progress(percent, stage)

    if not force and _fresh(date, platforms, root=root):
        manifest = _manifest(date, root=root)
        report("done", 1.0, "命中 6 小时缓存", cached=True)
        return {**manifest, "ok": True, "cached": True, "date": date,
                "degraded": manifest.get("degraded_platforms") or []}

    report("running", 0.0, "启动三平台采集")
    all_events: dict[str, list[dict]] = {}
    stats: dict[str, dict] = {}
    degraded_platforms: list[str] = []
    try:
        for index, name in enumerate(platforms):
            base = index / max(len(platforms), 1)
            report("running", base, f"{PLATFORM_LABEL[name]}：开始采集")

            def sub_progress(value: float, stage: str, _base=base,
                             _slice=1 / max(len(platforms), 1)) -> None:
                report("running", _base + _slice * max(0.0, min(1.0, value)), stage)

            try:
                events, stat = _collect_platform(name, top, per_group_cap, keywords,
                                                 date, sub_progress, root=root)
            except Exception as exc:  # noqa: BLE001 —— 单平台失败降级，不拖垮其它平台
                degraded_platforms.append(name)
                stats[name] = {"platform": name, "n_items": 0, "n_images": 0, "n_failed": 0,
                               "degraded": [f"{type(exc).__name__}: {exc}"],
                               "coverage": {"groups": 0, "max_per_group": 0}}
                continue
            all_events[name] = events
            stats[name] = stat

        merged = [row for rows in all_events.values() for row in rows]
        manifest = {
            "ok": bool(merged),
            "date": date,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "generated_ts": time.time(),
            "cached_until": time.time() + CACHE_SECONDS,
            "status": "complete" if merged else "degraded",
            "n_items": len(merged),
            "n_images": sum(1 for row in merged if row["images"]),
            "n_failed": sum(int(stat.get("n_failed") or 0) for stat in stats.values()),
            "coverage": coverage(merged),
            "sources": {f"ecom:{name}": len(rows) for name, rows in all_events.items()},
            "platform_stats": stats,
            "degraded_platforms": degraded_platforms,
            "degraded_categories": [item for stat in stats.values()
                                    for item in stat.get("degraded") or []],
            "elapsed_s": round(time.time() - started, 1),
            # 兼容旧前端字段
            "platform": platform,
            "degraded": degraded_platforms,
            "groups": manifest_groups(merged),
            "elapsed_ms": int((time.time() - started) * 1000),
        }
        db.save_ecom_manifest(date, manifest, root=root)
        cleanup(root)
        try:
            card_snapshot(date=date, limit=1000, root=root)
        except Exception:  # noqa: BLE001 —— 列表缓存失败不影响采集结果
            pass
        report("done", 1.0,
               f"采集完成：{manifest['n_items']} 条 / {manifest['n_images']} 图",
               metrics={"n_items": manifest["n_items"], "n_images": manifest["n_images"],
                        "n_groups": manifest["coverage"]["groups"]},
               degraded_platforms=degraded_platforms)
        return manifest
    except Exception as exc:  # noqa: BLE001
        report("failed", 0.0, f"采集失败：{type(exc).__name__}", error=str(exc)[:400])
        raise


def manifest_groups(rows: list[dict]) -> int:
    return len({(row.get("source_platform") or row.get("platform"), row.get("group"))
                for row in rows})


# --------------------------------------------------------------------- 读取
def snapshot(platform: str = "", date: str = "", limit: int = 600, *,
             root: Path | None = None) -> dict[str, Any]:
    """读某日快照（结构对齐 DR ``tools_ecom.snapshot``，从 SQLite 读取）。"""
    db = _db()
    avail = sorted(db.list_ecom_dates(limit=30, root=root))
    day = str(date or (avail[-1] if avail else "")).replace("-", "")
    if not day or day not in set(avail):
        return {"date": day, "dates_available": avail[-14:], "items": [],
                "platforms": {}, "metrics": {"n_items": 0, "n_images": 0, "n_groups": 0},
                "manifest": {}, "degraded": [], "degraded_categories": [],
                "n_total": 0, "groups": {}}
    wanted = [platform] if platform and platform in PLATFORMS else list(PLATFORMS)
    rows: list[dict] = []
    for name in wanted:
        for row in db.get_ecom_items(day, name, root=root):
            row["platform"] = name
            row["source_platform"] = name
            row.setdefault("rights", "reference_only")
            for image in row.get("images") or []:
                rel = str(image.get("url") or image.get("file") or "")
                image["url"] = rel
                image["file"] = rel
            first = (row.get("images") or [{}])[0]
            row["image_url"] = str(first.get("file") or first.get("url") or "")
            rows.append(row)

    grouped = {name: sorted((row for row in rows if row.get("platform") == name),
                            key=lambda row: int(row.get("rank") or 999)) for name in wanted}
    interleaved: list[dict] = []
    longest = max((len(group) for group in grouped.values()), default=0)
    for index in range(longest):
        for name in wanted:
            group = grouped.get(name) or []
            if index < len(group):
                interleaved.append(group[index])
    items = interleaved[: max(1, min(int(limit), 1000))]

    manifest = _manifest(day, root=root)
    platforms = {name: sum(1 for row in items if row.get("platform") == name)
                 for name in wanted}
    group_keys = {(row.get("source_platform"), row.get("group")) for row in items}
    groups: dict[str, int] = {}
    for row in items:
        key = f"{row.get('source_platform')}::{row.get('group')}"
        groups[key] = groups.get(key, 0) + 1
    return {
        "date": day,
        "dates_available": avail[-14:],
        "platforms": platforms,
        "items": items,
        "manifest": manifest,
        "metrics": {
            "n_items": len(items),
            "n_images": sum(1 for row in items if row.get("image_url")),
            "n_groups": len(group_keys),
        },
        "degraded": manifest.get("degraded_platforms") or [],
        "degraded_categories": manifest.get("degraded_categories") or [],
        "n_total": len(items),
        "groups": dict(sorted(groups.items(), key=lambda kv: -kv[1])[:20]),
        "cached": True,
    }


def _project_card(row: dict) -> dict:
    """只留爆款图片卡片和详情要用的字段。"""
    images = row.get("images") or []
    first = images[0] if images else {}
    rel = str(first.get("file") or first.get("url") or row.get("image_url") or "")
    meta = row.get("item_meta") if isinstance(row.get("item_meta"), dict) else {}
    return {
        "event_id": row.get("event_id") or "",
        "title": row.get("title") or "",
        "url": row.get("url") or "",
        "platform": row.get("platform") or "",
        "source_platform": row.get("source_platform") or row.get("platform") or "",
        "group": row.get("group") or "",
        "rank": row.get("rank"),
        "heat_percentile": row.get("heat_percentile") or 0,
        "image_url": rel,
        "images": [{"file": rel, "url": rel}] if rel else [],
        "item_meta": {
            "rank": meta.get("rank", row.get("rank")),
            "price": str(meta.get("price") or ""),
            "sales_text": str(meta.get("sales_text") or ""),
            "month_sales": meta.get("month_sales") or 0,
            "shop": str(meta.get("shop") or ""),
        },
        "rights": "reference_only",
    }


def _card_version(day: str, root: Path | None) -> str:
    db = _db()
    manifest = db.get_ecom_manifest(day, root=root)
    conn = db.connect_hotspot(root)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM ecom_items WHERE date = ?", (day,)
    ).fetchone()
    count = int(row["n"] if row else 0)
    return f"{manifest.get('generated_ts') or ''}:{count}"


def _card_file(day: str, root: Path | None) -> Path:
    return _db().db_root(root) / "ecom_cards" / f"{day}.json"


def _empty_cards(day: str, avail: list[str]) -> dict[str, Any]:
    return {"date": day, "dates_available": avail[-14:], "items": [],
            "platforms": {}, "metrics": {"n_items": 0, "n_images": 0, "n_groups": 0},
            "manifest": {}, "degraded": [], "degraded_categories": [],
            "n_total": 0, "groups": {}}


def _pack_cards(items: list[dict], manifest: dict, avail: list[str], day: str,
                platform: str, limit: int) -> dict[str, Any]:
    wanted = [platform] if platform and platform in PLATFORMS else list(PLATFORMS)
    chosen = [row for row in items if row.get("platform") in wanted]
    shown = chosen[: max(1, min(int(limit), 1000))]
    platforms = {name: sum(1 for row in shown if row.get("platform") == name) for name in wanted}
    group_keys = {(row.get("source_platform"), row.get("group")) for row in shown}
    groups: dict[str, int] = {}
    for row in shown:
        key = f"{row.get('source_platform')}::{row.get('group')}"
        groups[key] = groups.get(key, 0) + 1
    return {
        "date": day,
        "dates_available": avail[-14:],
        "platforms": platforms,
        "items": shown,
        "manifest": manifest,
        "metrics": {
            "n_items": len(shown),
            "n_images": sum(1 for row in shown if row.get("image_url")),
            "n_groups": len(group_keys),
        },
        "degraded": manifest.get("degraded_platforms") or [],
        "degraded_categories": manifest.get("degraded_categories") or [],
        "n_total": len(shown),
        "groups": dict(sorted(groups.items(), key=lambda kv: -kv[1])[:20]),
        "cached": True,
    }


def _build_card_items(day: str, root: Path | None) -> tuple[list[dict], dict]:
    """一次读出当天商品，按与 snapshot 相同的跨平台轮转排序，并投影成卡片。"""
    db = _db()
    grouped: dict[str, list[dict]] = {name: [] for name in PLATFORMS}
    for row in db.get_ecom_items(day, root=root):
        name = str(row.get("platform") or "")
        if name not in grouped:
            continue
        row["source_platform"] = name
        grouped[name].append(row)
    for name in grouped:
        grouped[name].sort(key=lambda row: int(row.get("rank") or 999))
    interleaved: list[dict] = []
    longest = max((len(group) for group in grouped.values()), default=0)
    for index in range(longest):
        for name in PLATFORMS:
            group = grouped[name]
            if index < len(group):
                interleaved.append(_project_card(group[index]))
    return interleaved[:1000], _manifest(day, root=root)


def _read_card_file(day: str, version: str, root: Path | None) -> dict | None:
    path = _card_file(day, root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("version") != version:
        return None
    items = data.get("items")
    manifest = data.get("manifest")
    if not isinstance(items, list) or not isinstance(manifest, dict):
        return None
    return {"items": items, "manifest": manifest, "dates": data.get("dates") or []}


def _write_card_file(day: str, version: str, items: list[dict], manifest: dict,
                     avail: list[str], root: Path | None) -> None:
    path = _card_file(day, root)
    payload = json.dumps({
        "version": version,
        "items": items,
        "manifest": manifest,
        "dates": avail[-14:],
    }, ensure_ascii=False).encode("utf-8")
    _write_atomic(path, payload)


def card_snapshot(platform: str = "", date: str = "", limit: int = 600, *,
                  root: Path | None = None) -> dict[str, Any]:
    """爆款图片列表。版本没变时读内存或 ecom_cards 文件，不再扫商品 JSON。"""
    db = _db()
    avail = sorted(db.list_ecom_dates(limit=30, root=root))
    day = str(date or (avail[-1] if avail else "")).replace("-", "")
    if not day or day not in set(avail):
        return _empty_cards(day, avail)
    version = _card_version(day, root)
    key = (day, version)
    with _CARD_LOCK:
        cached = _CARD_MEM.get(key)
    if cached is None:
        cached = _read_card_file(day, version, root)
    if cached is None:
        with _CARD_LOCK:
            cached = _CARD_MEM.get(key)
            if cached is None:
                items, manifest = _build_card_items(day, root)
                cached = {"items": items, "manifest": manifest, "dates": avail[-14:]}
                _CARD_MEM[key] = cached
                if len(_CARD_MEM) > 8:
                    _CARD_MEM.pop(next(iter(_CARD_MEM)), None)
                try:
                    _write_card_file(day, version, items, manifest, avail, root)
                except OSError:
                    pass
    return _pack_cards(cached["items"], cached["manifest"], avail, day, platform, limit)


def image_blob(date: str, platform: str, rel: str, *,
               root: Path | None = None) -> tuple[bytes, str] | None:
    """从 ``cache.db`` 读取图片二进制与 content_type。"""
    return _db().get_ecom_image(date, platform, rel, root=root)


def read_progress(date: str = "", *, root: Path | None = None) -> dict[str, Any]:
    day = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    prog = _db().get_ecom_progress(day, root=root)
    if not prog:
        return {"status": "idle", "date": day, "percent": 0.0, "stage": ""}
    return prog


def dates(limit: int = 14, *, root: Path | None = None) -> list[str]:
    """已有快照的日期（新→旧）。"""
    return _db().list_ecom_dates(limit=int(limit), root=root)


# --------------------------------------------------------------------- 兼容旧入口
def pull(platform: str = "amazon", *, top: int = 100, cap: int = 6,
         keywords: str = "", date: str = "",
         progress: Progress | None = None,
         root: Path | None = None) -> dict[str, Any]:
    """单平台采集（保留旧调用签名，写入 SQLite）。"""
    db = _db()
    started = time.monotonic()
    date = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    if platform not in PLATFORMS:
        raise ValueError(f"不支持的平台 {platform}，可选 {list(PLATFORMS)}")
    if platform == "amazon":
        groups, degraded = amazon_pool(progress)
    else:
        words = [w.strip() for w in keywords.split(",") if w.strip()]
        groups, degraded = maishou_pool(1 if platform == "taobao" else 2, platform,
                                        words or (TAOBAO_KEYWORDS if platform == "taobao"
                                                  else JD_KEYWORDS), progress=progress)
    selected = round_robin(groups, int(top), int(cap))
    if not selected:
        result = {"ok": False, "platform": platform, "date": date,
                  "code": "E04", "message": f"{PLATFORM_LABEL[platform]} 采集失败",
                  "degraded": degraded}
        db.set_ecom_progress(date, result, root=root)
        return result
    images = download_all(selected, date, platform, lambda done, total: (
        progress(0.6 + 0.35 * done / max(total, 1), f"下载图片 {done}/{total}")
        if progress else None), root=root)
    events = build_events(platform, selected, date, images)
    db.replace_ecom_items(date, platform, events, root=root)
    failed = sum(1 for v in images.values() if not v.get("file"))
    result = {
        "ok": True, "platform": platform, "date": date,
        "n_items": len(events), "n_images": sum(len(e["images"]) for e in events),
        "n_download_failed": failed, "degraded": degraded,
        "groups": len(groups), "elapsed_s": round(time.monotonic() - started, 1),
    }
    manifest = db.get_ecom_manifest(date, root=root)
    manifest.update({**result, "generated_ts": time.time(),
                     "platforms": sorted({*(manifest.get("platforms") or []), platform})})
    db.save_ecom_manifest(date, manifest, root=root)
    return result
