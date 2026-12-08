"""本机/内网地址判断: 自建服务不该走全局代理.

宿主按 host 应用 ``network.proxy``; 用户开了全局代理时, 打给 192.168.x.x:8080 的请求会被送进代理,
表现为「连不上 qb/Jackett」. 这里按地址族判定, 私网与回环一律直连, 公网才允许走代理.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit


def use_proxy_for(url: str) -> bool:
    """私网 / 回环 / .local 直连; 其余交给宿主代理策略."""
    host = (urlsplit(url).hostname or "").strip().lower()
    if not host:
        return True
    if host in {"localhost", "host.docker.internal"} or host.endswith(".local"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (address.is_private or address.is_loopback or address.is_link_local)
