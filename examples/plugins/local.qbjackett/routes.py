"""插件路由: 测试连接 / 搜索 / 下发.

路由挂在 ``/api/plugin/local.qbjackett/`` 下, 复用宿主的 Bearer / cookie 鉴权.
浏览器拿不到 ``Link`` 与 ``apikey``: 搜索结果先在插件内存里存一份 TTL 缓存, 前端只拿到 ``key``,
下发时由服务端按 key 取回真实链接并自己下载种子, 这样浏览器无法让插件去拉任意 URL.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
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

#: 最近一次搜索的快照: 下发时按 key 取回真实链接, 回到搜索页/重启后默认回显上次结果.
#: TTL 给到 7 天: 缓存落盘后用户明天点"下发"不该报过期; 链接本身 (/dl?path=磁力/种子) 也不带时效.
_CACHE_TTL_S = 7 * 24 * 3600
#: 落盘的上限 (1 MiB). 超了从列表尾部丢条目, 保证文件不会无限长.
_CACHE_MAX_BYTES = 1024 * 1024
#: 存在插件 data_dir 下; 含 link / magnet (带 apikey), 只留在服务端, 不出网关.
_CACHE_FILE = "search-cache.json"


@dataclass
class SearchSnapshot:
    """最近一次搜索: 查询词 + 结果列表. ``saved_at`` 用墙上时钟, 重启后还能算 TTL."""

    query: str = ""
    indexer: str = "all"
    saved_at: float = 0.0
    results: list[JackettResult] = field(default_factory=list)


def _result_to_dict(result: JackettResult) -> dict[str, Any]:
    return {
        "key": result.key,
        "title": result.title,
        "size": result.size,
        "seeders": result.seeders,
        "peers": result.peers,
        "published": result.published,
        "indexer": result.indexer,
        "category": result.category,
        "link": result.link,
        "magnet": result.magnet,
        "infohash": result.infohash,
    }


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _result_from_dict(data: dict[str, Any]) -> JackettResult | None:
    key = str(data.get("key") or "").strip()
    title = str(data.get("title") or "").strip()
    link = str(data.get("link") or "")
    magnet = data.get("magnet") or None
    infohash = data.get("infohash") or None
    if not key or not title or not (link or magnet or infohash):
        return None
    return JackettResult(
        key=key,
        title=title,
        size=_opt_int(data.get("size")),
        seeders=_opt_int(data.get("seeders")),
        peers=_opt_int(data.get("peers")),
        published=str(data.get("published")) if data.get("published") else None,
        indexer=str(data.get("indexer")) if data.get("indexer") else None,
        category=str(data.get("category")) if data.get("category") else None,
        link=link,
        magnet=str(magnet) if magnet else None,
        infohash=str(infohash) if infohash else None,
    )


class SearchCache:
    """最近一次搜索快照, 落盘到 ``data_dir/search-cache.json`` (上限 1 MiB).

    持久化是为了两件事: 切回搜索页默认显示上次结果; 重启后点"下发"还能按 key 取回真实链接.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._snapshot = SearchSnapshot()
        if path is not None:
            self._load()

    def _encode(self, snapshot: SearchSnapshot) -> bytes | None:
        payload = {
            "version": 1,
            "query": snapshot.query,
            "indexer": snapshot.indexer,
            "saved_at": snapshot.saved_at,
            "results": [_result_to_dict(result) for result in snapshot.results],
        }
        blob = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return blob if len(blob) <= _CACHE_MAX_BYTES else None

    def _load(self) -> None:
        path = self._path
        if path is None or not path.is_file():
            return
        try:
            raw = path.read_bytes()
            if len(raw) > _CACHE_MAX_BYTES:
                return
            data = json.loads(raw.decode("utf-8"))
        except OSError, ValueError:
            return
        if not isinstance(data, dict):
            return
        results: list[JackettResult] = []
        for item in data.get("results") or []:
            parsed = _result_from_dict(item) if isinstance(item, dict) else None
            if parsed is not None:
                results.append(parsed)
        saved_at = data.get("saved_at")
        self._snapshot = SearchSnapshot(
            query=str(data.get("query") or ""),
            indexer=str(data.get("indexer") or "all"),
            saved_at=float(saved_at) if isinstance(saved_at, int | float) else 0.0,
            results=results,
        )

    def _save(self) -> None:
        path = self._path
        if path is None:
            return
        blob = self._encode(self._snapshot)
        if blob is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_bytes(blob)
            with contextlib.suppress(OSError):
                tmp.chmod(0o600)
            tmp.replace(path)
        except OSError:
            logger.warning("search cache write failed", exc_info=True)

    async def put(self, query: str, indexer: str, results: list[JackettResult]) -> None:
        async with self._lock:
            saved_at = time.time()
            kept = list(results)
            snapshot = SearchSnapshot(query=query, indexer=indexer, saved_at=saved_at, results=kept)
            # 1 MiB 预算: 超了从列表尾部丢, 直到放得下. 100 条正常结果 ~ 100KB, 远不到上限.
            while self._encode(snapshot) is None and kept:
                kept.pop()
                snapshot = SearchSnapshot(query=query, indexer=indexer, saved_at=saved_at, results=kept)
            self._snapshot = snapshot
            self._save()

    async def get(self, key: str) -> JackettResult | None:
        snapshot = self._snapshot
        if not snapshot.results or time.time() - snapshot.saved_at > _CACHE_TTL_S:
            return None
        for result in snapshot.results:
            if result.key == key:
                return result
        return None

    def latest(self) -> dict[str, Any]:
        """回显用: 只暴露 public() 字段, 不含 link / magnet / apikey."""
        snapshot = self._snapshot
        items = [result.public() for result in snapshot.results if result.public()["key"]]
        return {
            "query": snapshot.query,
            "indexer": snapshot.indexer,
            "saved_at": snapshot.saved_at or None,
            "count": len(items),
            "items": items,
        }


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
        data_dir: Path | None = None,
    ) -> None:
        self._context = context
        self._config = config
        self._web = web_client
        self._staging_dir = staging_dir
        self._cache = SearchCache(data_dir / _CACHE_FILE if data_dir is not None else None)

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
        await self._cache.put(query=query, indexer=indexer, results=results)
        return {"items": [result.public() for result in results], "count": len(results), "query": query}

    async def search_latest(self, _payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """切回搜索页时默认显示最近一次搜索结果."""
        return self._cache.latest()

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
            content: bytes | None = None
            link_error: str | None = None
            try:
                content, magnet = await _fetch_torrent_or_magnet(self._web, result.link)
            except SourceError as exc:
                link_error = _reason(exc)
            except PluginHttpError as exc:
                link_error = exc.detail
            if content is not None:
                torrent_path = await asyncio.to_thread(staging.write_torrent, self._staging_dir, content)
                infohash = infohash or staging.infohash(content)
                await asyncio.to_thread(staging.cleanup, self._staging_dir)
            elif magnet is not None:
                infohash = infohash or staging.infohash_from_magnet(magnet)
            elif result.magnet:
                # 链接取不回来但 Torznab 自带 magneturl: 回退到磁力, 别让一个坏链接挡住下发.
                logger.warning("torrent link failed (%s), falling back to magneturl", link_error)
                magnet = result.magnet
                infohash = infohash or staging.infohash_from_magnet(magnet)
            else:
                raise PluginHttpError(502, f"取回种子失败: {link_error or '上游未返回种子'}") from None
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
