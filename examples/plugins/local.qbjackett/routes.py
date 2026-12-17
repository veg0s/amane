"""插件路由: 测试连接 / 搜索 / 下发.

路由挂在 ``/api/plugin/local.qbjackett/`` 下, 复用宿主的 Bearer / cookie 鉴权.
浏览器拿不到 ``Link`` 与 ``apikey``: 搜索结果先在插件内存里存一份 TTL 缓存, 前端只拿到 ``key``,
下发时由服务端按 key 取回真实链接并自己下载种子, 这样浏览器无法让插件去拉任意 URL.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from amane.plugin import DownloadJob, PluginHttpError, SourceError

from . import staging
from .config_model import Config, JackettConfig, Mapping, QbConfig
from .jackett import JackettClient, JackettResult
from .netutil import use_proxy_for
from .qb import QbClient

if TYPE_CHECKING:
    from pathlib import Path

    from amane.plugin import PluginContext, WebClient

logger = logging.getLogger(__name__)

#: 搜索结果缓存: 下发时按 key 取回真实链接. 10 分钟足够用户看完列表, 也避免无限增长.
_CACHE_TTL_S = 600
_CACHE_MAX = 500


@dataclass
class SearchCache:
    entries: dict[str, tuple[float, JackettResult]] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def put(self, results: list[JackettResult]) -> None:
        async with self.lock:
            now = time.monotonic()
            self.entries = {key: value for key, value in self.entries.items() if now - value[0] < _CACHE_TTL_S}
            for result in results:
                self.entries[result.key] = (now, result)
            if len(self.entries) > _CACHE_MAX:
                ordered = sorted(self.entries.items(), key=lambda item: item[1][0], reverse=True)
                self.entries = dict(ordered[:_CACHE_MAX])

    async def get(self, key: str) -> JackettResult | None:
        async with self.lock:
            found = self.entries.get(key)
            if found is None:
                return None
            if time.monotonic() - found[0] > _CACHE_TTL_S:
                self.entries.pop(key, None)
                return None
            return found[1]


def _qb_config(payload: dict[str, Any], fallback: QbConfig) -> QbConfig:
    """测试按钮要测**未保存**的表单值: 未给出的字段用已保存配置兜底."""
    merged = fallback.model_dump()
    for key in ("url", "username", "password", "api_key", "verify_tls", "paused"):
        if key in payload:
            merged[key] = payload[key]
    return QbConfig.model_validate(merged)


def _jackett_config(payload: dict[str, Any], fallback: JackettConfig) -> JackettConfig:
    merged = fallback.model_dump()
    for key in ("url", "api_key", "verify_tls"):
        if key in payload:
            merged[key] = payload[key]
    return JackettConfig.model_validate(merged)


class Routes:
    """一个插件实例的路由实现; 配置在 rebuild 时重建, 因此这里持有的都是当轮快照."""

    def __init__(
        self,
        *,
        context: PluginContext,
        config: Config,
        web_client: WebClient,
        staging_dir: Path,
    ) -> None:
        self._context = context
        self._config = config
        self._web = web_client
        self._staging_dir = staging_dir
        self._cache = SearchCache()

    # --- 测试连接 ---

    async def test_qb(self, payload: dict[str, Any]) -> dict[str, Any]:
        config = _qb_config(payload, self._config.qb)
        if not config.url:
            raise PluginHttpError(400, "请先填写下载器地址")
        if not (config.api_key or (config.username and config.password)):
            raise PluginHttpError(400, "请填写 API Key, 或用户名与密码")
        version = await QbClient(config, self._web, max_attempts=1).version()
        return {"ok": True, "detail": version}

    async def test_jackett(self, payload: dict[str, Any]) -> dict[str, Any]:
        config = _jackett_config(payload, self._config.jackett)
        if not config.url:
            raise PluginHttpError(400, "请先填写索引器地址")
        if not config.api_key:
            raise PluginHttpError(400, "请填写 Jackett API Key")
        detail = await JackettClient(base_url=config.url, api_key=config.api_key, web=self._web, max_attempts=1).check()
        return {"ok": True, "detail": detail}

    # --- 搜索 ---

    async def search(self, payload: dict[str, Any]) -> dict[str, Any]:
        query = str(payload.get("query") or "").strip()
        indexer = str(payload.get("indexer") or "all").strip() or "all"
        limit = payload.get("limit")
        limit_value = int(limit) if isinstance(limit, int | float) else 100
        config = self._config.jackett
        if not config.enabled:
            raise PluginHttpError(400, "索引器尚未配置: 请先在索引器设置里填写地址与 API Key")
        # 聚合搜索本身就要几十秒: 不重试, 一次没成由用户重按; 重试只会把网关预算耗光.
        client = JackettClient(base_url=config.url or "", api_key=config.api_key or "", web=self._web, max_attempts=1)
        results = await client.search(query, indexer=indexer, limit=limit_value)
        await self._cache.put(results)
        return {"items": [result.public() for result in results], "count": len(results)}

    # --- 下发 ---

    async def download(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload.get("key") or "").strip()
        if not key:
            raise PluginHttpError(400, "缺少结果标识")
        library_id = payload.get("library_id")
        if not isinstance(library_id, int | float):
            raise PluginHttpError(400, "请选择目标媒体库")
        library_id = int(library_id)
        want_tag = str(payload.get("tag") or "").strip()

        result = await self._cache.get(key)
        if result is None:
            raise PluginHttpError(409, "结果已过期, 请重新搜索后再下发")

        host = self._context.host
        if host is None:
            raise PluginHttpError(503, "宿主未提供任务能力, 无法下发")
        libraries = {library.id: library for library in await host.libraries()}
        library = libraries.get(library_id)
        if library is None:
            raise PluginHttpError(404, f"媒体库 {library_id} 不存在")

        mapping = self._pick_mapping(library_id, want_tag)
        savepath = (mapping.savepath_override if mapping and mapping.savepath_override else None) or library.path
        tags = (mapping.tag,) if mapping and mapping.tag else ()

        torrent_path: Path | None = None
        infohash = result.infohash
        magnet = None
        if result.link:
            try:
                content, magnet = await _fetch_torrent_or_magnet(self._web, result.link)
            except SourceError as exc:
                raise PluginHttpError(502, f"取回种子失败: {_reason(exc)}") from exc
            if content is not None:
                torrent_path = await asyncio.to_thread(staging.write_torrent, self._staging_dir, content)
                infohash = infohash or staging.infohash(content)
                await asyncio.to_thread(staging.cleanup, self._staging_dir)
            else:
                infohash = infohash or (staging.infohash_from_magnet(magnet) if magnet else None)
        elif result.magnet:
            magnet = result.magnet
            infohash = infohash or staging.infohash_from_magnet(magnet)
        else:
            raise PluginHttpError(502, "该结果既没有种子下载地址也没有磁力链接")

        job = DownloadJob(
            library_id=library_id,
            savepath=savepath,
            title=result.title,
            tracker=result.indexer or "",
            infohash=infohash,
            torrent_path=torrent_path,
            magnet=magnet,
            category=None,
            tags=tags,
        )
        task_id = await host.submit_download(job)
        logger.info("download submitted: task=%s library=%s tag=%s", task_id, library_id, tags)
        return {"task_id": task_id, "savepath": savepath, "tags": list(tags)}

    def _pick_mapping(self, library_id: int, want_tag: str) -> Mapping | None:
        candidates = [mapping for mapping in self._config.qb.mappings if mapping.library_id == library_id]
        if want_tag:
            for mapping in candidates:
                if mapping.tag.casefold() == want_tag.casefold():
                    return mapping
        return candidates[0] if candidates else None

    # --- 状态 ---

    async def state(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "qb": {"configured": self._config.qb.enabled, "mappings": len(self._config.qb.mappings)},
            "jackett": {"configured": self._config.jackett.enabled},
            "poll_interval_s": self._config.qb.poll_interval_s,
        }


_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_LINK_REDIRECTS = 5


async def _fetch_torrent_or_magnet(web: WebClient, link: str) -> tuple[bytes | None, str | None]:
    """取回种子字节或磁力链接, 二者必有其一.

    Jackett 的 ``/dl/<indexer>/`` 有两种去向: 直接回 ``.torrent`` 字节, 或 **302 到 ``magnet:``**
    (很多索引器只给磁力). 开着自动跟随的话 curl 会报
    ``The redirect target URL could not be parsed: Unsupported URL scheme`` —— libcurl 不会跟随
    非 http(s) 的重定向. 所以这里手动跟跳, 碰到 ``magnet:`` 就当结果返回.

    禁用自动跟随后, 302+Location 由宿主 ``WebClient`` 视为正常响应返回 (不抛), 状态码与 Location 自行判定.
    """
    current = link
    for _ in range(_MAX_LINK_REDIRECTS + 1):
        response = await web.request(
            "GET",
            current,
            headers={"Accept": "application/x-bittorrent, */*;q=0.5"},
            use_proxy=use_proxy_for(current),
            timeout=30.0,
            max_attempts=2,
            allow_redirects=False,
        )
        location = (response.headers.get("Location") or "").strip()
        if response.status_code in _REDIRECT_STATUSES and location:
            target = urljoin(current, location)
            if target.lower().startswith("magnet:"):
                return None, target
            if target.lower().startswith(("http://", "https://")):
                current = target
                continue
            raise PluginHttpError(502, "取回种子失败: 重定向到了不支持的地址")
        content = response.content
        if not content:
            raise PluginHttpError(502, "取回种子失败: 上游返回了空内容")
        return content, None
    raise PluginHttpError(502, "取回种子失败: 重定向次数过多")


def _reason(exc: SourceError) -> str:
    status = getattr(exc, "http_status", None)
    return f"HTTP {status}" if status else str(getattr(exc, "reason", None) or "网络错误")
