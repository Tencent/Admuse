"""COS 上传桥接层。

复刻自 summary/dashboard/server/replicate_service.py:197-300。
三种 COS 接入模式（Domain / Endpoint / Region）按环境变量自动选择；
cos-internal.* 展示 URL 自动归一到 cos.* 供公网浏览器直访。
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

from server.config import COS_DEFAULTS

logger = logging.getLogger("adcreativebuddy.cos")


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def _make_cos_client() -> Any:
    """三种模式按 (COS_DOMAIN, COS_ENDPOINT) 组合选取。"""
    from qcloud_cos import CosConfig, CosS3Client

    proxy = _env("COS_PROXY")
    proxies = {"http": proxy, "https": proxy} if proxy else None
    scheme = _env("COS_SCHEME", "https").lower()
    domain = _env("COS_DOMAIN")
    endpoint = _env("COS_ENDPOINT")
    region = _env("COS_REGION", COS_DEFAULTS["region"])
    timeout = int(_env("COS_TIMEOUT", "30"))
    service_domain = _env("COS_SERVICE_DOMAIN", "service.cos.tencentcos.cn")

    kwargs: dict[str, Any] = dict(
        Scheme=scheme,
        Secret_id=_env("COS_SECRET_ID"),
        Secret_key=_env("COS_SECRET_KEY"),
        Token=None,
        Timeout=timeout,
        Proxies=proxies,
    )
    if domain:
        kwargs["Domain"] = domain
    elif endpoint:
        kwargs["Endpoint"] = endpoint
        kwargs["ServiceDomain"] = service_domain
        kwargs["Region"] = region
    else:
        kwargs["Region"] = region
    return CosS3Client(CosConfig(**kwargs))


def build_cos_key(filename: str) -> str:
    """生成完整对象 key。filename 不要带前导 /"""
    prefix = COS_DEFAULTS["key_prefix"].strip("/")
    safe = filename.replace("/", "_").replace(" ", "_")
    return f"{prefix}/{safe}"


def cos_url_for(key: str) -> str:
    """构造对外展示 URL。cos-internal / cos-external 归一到 cos. 公网域名。"""
    domain = _env("COS_DOMAIN")
    endpoint = _env("COS_ENDPOINT")
    bucket = _env("COS_BUCKET", COS_DEFAULTS["bucket"])
    region = _env("COS_REGION", COS_DEFAULTS["region"])
    if domain:
        base = domain
    elif endpoint:
        display = endpoint
        for prefix in ("cos-internal.", "cos-external."):
            if display.startswith(prefix):
                display = "cos." + display[len(prefix):]
                break
        base = f"{bucket}.{display}"
    else:
        base = f"{bucket}.cos.{region}.myqcloud.com"
    base = base.rstrip("/")
    normalized = key if key.startswith("/") else "/" + key
    return f"https://{base}{normalized}"


_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
    ".mp4": "video/mp4", ".webm": "video/webm", ".json": "application/json",
    ".js": "application/javascript", ".css": "text/css", ".txt": "text/plain; charset=utf-8",
}


def _upload_headers(local_path: Path) -> dict[str, str]:
    """按扩展名设置 Content-Type，并强制 inline。

    COS 默认给 html 打 Content-Disposition: attachment + x-cos-force-download，
    浏览器会**下载而不是渲染** —— 画布 iframe 因此空白。显式 inline 才可内联渲染。
    """
    suffix = local_path.suffix.lower()
    headers: dict[str, str] = {"ContentDisposition": "inline"}
    ctype = _CONTENT_TYPES.get(suffix)
    if ctype:
        headers["ContentType"] = ctype
    return headers


def upload_to_cos(local_path: Path, cos_key: str) -> str:
    """上传本地文件到 COS，返回公网展示 URL。失败重试 3 次。"""
    client = _make_cos_client()
    bucket = _env("COS_BUCKET", COS_DEFAULTS["bucket"])
    headers = _upload_headers(local_path)
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            client.put_object_from_local_file(
                Bucket=bucket,
                LocalFilePath=str(local_path),
                Key=cos_key,
                **headers,
            )
            url = cos_url_for(cos_key)
            logger.info("cos.upload.ok · attempt=%d key=%s", attempt, cos_key)
            return url
        except Exception as exc:
            last_error = exc
            logger.warning("cos.upload.retry · attempt=%d err=%s", attempt, exc)
            if attempt < 3:
                time.sleep(attempt)
    raise RuntimeError(f"COS 上传失败（重试 3 次）: {last_error}")
