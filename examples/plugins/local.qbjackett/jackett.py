"""Jackett 客户端: 走 Torznab 接口.

选 Torznab XML 而不是 Jackett 自己的 ``/api/v2.0/indexers/all/results`` JSON: 后者是 Jackett WebUI
用的内部接口, 要 cookie 会话, 且不承诺稳定; Torznab 是它对外承诺的那一层, 只要 ``apikey`` 就能调用.
解析用 stdlib ``xml.etree.ElementTree``, 因为插件不能声明第三方依赖.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import urlencode

from amane.plugin import PluginHttpError, SourceError, WebClient

from .netutil import use_proxy_for

#: Torznab 一次最多返回的条数; Jackett 侧多数索引器上限 100.
DEFAULT_LIMIT = 100

#: 聚合搜索要让 Jackett 把所有索引器都问一遍 (多个站实测 40s 上下), 不能按单站的 20~30s 算.
#: 宿主插件网关的单路由上限是 180s (PLUGIN_ROUTE_TIMEOUT_S), 这里留出余量.
SEARCH_TIMEOUT_S = 120.0
#: caps 只是能力探测, 一次应答就够; 短超时以便快速失败.
CHECK_TIMEOUT_S = 20.0


@dataclass(frozen=True, slots=True)
class JackettResult:
    """一条搜索结果. ``link`` / ``magnet`` 含 apikey, 只在插件进程内流转, 不回给浏览器."""

    key: str
    title: str
    size: int | None = None
    seeders: int | None = None
    peers: int | None = None
    published: str | None = None
    indexer: str | None = None
    category: str | None = None
    link: str = ""
    magnet: str | None = None
    infohash: str | None = None

    def public(self) -> dict[str, object]:
        """给前端的字段: 不含 link / magnet / apikey."""
        return {
            "key": self.key,
            "title": self.title,
            "size": self.size,
            "seeders": self.seeders,
            "peers": self.peers,
            "published": self.published,
            "indexer": self.indexer,
            "category": self.category,
            "infohash": self.infohash,
            "has_torrent": bool(self.link),
            "has_magnet": bool(self.magnet),
        }


def _int(value: str | None) -> int | None:
    if value is None or not value.strip():
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _attrs(item: ET.Element) -> dict[str, str]:
    """收集 ``torznab:attr``; 命名空间前缀在不同版本里可能不同, 只看扩展名尾段."""
    out: dict[str, str] = {}
    for child in item:
        tag = child.tag
        if not (tag.endswith("}attr") or tag == "attr"):
            continue
        name = child.get("name")
        value = child.get("value")
        if name and value is not None:
            out.setdefault(name, value)
    return out


class JackettClient:
    """一次配置对应一个实例; 由插件在 rebuild 时构造, 无状态可复用."""

    def __init__(self, *, base_url: str, api_key: str, web: WebClient, max_attempts: int | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._api_key = api_key
        self._web = web
        self._max_attempts = max_attempts

    async def _get(self, path: str, params: dict[str, str | int], *, timeout: float) -> bytes:
        query = urlencode({**params, "apikey": self._api_key})
        url = f"{self._base}{path}?{query}"
        try:
            response = await self._web.request(
                "GET",
                url,
                headers={"Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8"},
                use_proxy=use_proxy_for(self._base),
                timeout=timeout,
                max_attempts=self._max_attempts,
            )
        except SourceError as exc:
            raise self._translate(exc) from exc
        return response.content

    def _translate(self, exc: SourceError) -> PluginHttpError:
        """上游失败转成用户能据以行动的说明; 不把 URL / apikey 放进 detail."""
        status = getattr(exc, "http_status", None)
        if status == 401:
            return PluginHttpError(401, "Jackett 拒绝访问: API Key 无效或未填写")
        if status == 403:
            return PluginHttpError(403, "Jackett 拒绝访问: 该 API Key 权限不足")
        if status == 404:
            return PluginHttpError(502, "Jackett 接口不存在: 请确认地址与端口指向 Jackett 而不是别的服务")
        return PluginHttpError(502, f"无法连接 Jackett: {_reason_text(exc)}")

    async def check(self) -> str:
        """``t=caps`` 是 Torznab 的能力探测, 200 + 可解析即视为可用."""
        payload = await self._get("/api/v2.0/indexers/all/results/torznab/api", {"t": "caps"}, timeout=CHECK_TIMEOUT_S)
        try:
            root = ET.fromstring(payload)
        except ET.ParseError as exc:
            raise PluginHttpError(502, "Jackett 返回的不是 Torznab XML: 请确认地址指向 Jackett") from exc
        indexers = [element.text for element in root.iter() if element.tag.endswith("indexer")]
        names = [name for name in indexers if name]
        return f"Torznab 可用, 索引器 {len(names)} 个" if names else "Torznab 可用"

    async def search(self, query: str, *, indexer: str = "all", limit: int = DEFAULT_LIMIT) -> list[JackettResult]:
        term = query.strip()
        if not term:
            raise PluginHttpError(400, "搜索关键词不能为空")
        payload = await self._get(
            f"/api/v2.0/indexers/{_safe_indexer(indexer)}/results/torznab/api",
            {"t": "search", "q": term, "limit": str(max(1, min(limit, 200)))},
            timeout=SEARCH_TIMEOUT_S,
        )
        try:
            root = ET.fromstring(payload)
        except ET.ParseError as exc:
            raise PluginHttpError(502, "Jackett 返回的不是 Torznab XML, 无法解析结果") from exc

        results: list[JackettResult] = []
        for item in root.iter("item"):
            parsed = _to_result(item)
            if parsed is not None:
                results.append(parsed)
        return results


def _safe_indexer(indexer: str) -> str:
    """索引器名进 URL: 只放行字母数字和少量分隔符, 防止拼出别的路径."""
    cleaned = "".join(ch for ch in indexer if ch.isalnum() or ch in "-_.")
    return cleaned or "all"


def _to_result(item: ET.Element) -> JackettResult | None:
    title = (item.findtext("title") or "").strip()
    if not title:
        return None
    attrs = _attrs(item)
    link = (item.findtext("link") or "").strip()
    magnet = attrs.get("magneturl") or None
    infohash = attrs.get("infohash") or None
    if not link and not magnet and not infohash:
        return None
    guid = (item.findtext("guid") or "").strip()
    size = _int(item.findtext("size")) or _int(attrs.get("size"))
    return JackettResult(
        key=guid or infohash or link,
        title=title,
        size=size,
        seeders=_int(attrs.get("seeders")),
        peers=_int(attrs.get("peers")),
        published=(item.findtext("pubDate") or "").strip() or None,
        indexer=(item.findtext("jackettindexer") or "").strip() or None,
        category=attrs.get("category"),
        link=link,
        magnet=magnet,
        infohash=infohash,
    )


def _reason_text(exc: SourceError) -> str:
    status = getattr(exc, "http_status", None)
    if status:
        return f"HTTP {status}"
    reason = str(getattr(exc, "reason", None) or "")
    if "timeout" in reason.lower():
        return "等待超时 (聚合搜索较慢时可关闭响应慢的索引器)"
    return reason or "网络错误"
