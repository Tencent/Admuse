"""URL 安全校验（SSRF 防护）。

从原 `server/skills_registry/basic_tools.py` 抽出的公共实现：
平台工具（http_fetch/download_url）和 skill 脚本（ad-image-replica）都要用，
避免 skill 之间互相 import。
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


def check_url_safe(url: str) -> None:
    """只允许 http/https，禁本地/私有/保留段，禁用户名/密码。"""
    u = urlparse(url)
    if u.scheme not in ("http", "https"):
        raise RuntimeError(f"仅支持 http/https URL，收到：{u.scheme}")
    if u.username or u.password:
        raise RuntimeError("URL 不允许携带 userinfo")
    host = u.hostname or ""
    if not host:
        raise RuntimeError("URL 缺少 hostname")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise RuntimeError(f"域名解析失败：{host} · {exc}") from exc
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if (ip.is_private or ip.is_loopback or ip.is_reserved
                or ip.is_link_local or ip.is_multicast or ip.is_unspecified):
            raise RuntimeError(f"拒绝访问私有/保留 IP：{host} → {ip}")


# 兼容旧调用名
_check_url_safe = check_url_safe
