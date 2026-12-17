"""qbittorrent + Jackett 集成插件 (插件 API v2).

职责:
- 自带设置页 (iframe 加载 ``ui/index.html``), 通过插件路由测试连接;
- 以 Jackett (Torznab) 搜索, 把种子交给 qb, 并按"标签 → 媒体库"映射打标签、定保存路径;
- 轮询 qb 已完成任务, 命中映射后让宿主的对应媒体库执行一次"扫描新文件".
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amane.plugin import (
    DownloadBackend,
    DownloadJob,
    DownloadOutcome,
    IntegrationPlugin,
    PluginHttpError,
    PluginJob,
    PluginRequest,
    PluginRoute,
    SourceCapability,
    SourceDescriptor,
)

from .config_model import Config, QbConfig
from .poll import Poller
from .qb import QbClient
from .routes import Routes

if TYPE_CHECKING:
    from pydantic import BaseModel

    from amane.plugin import PluginContext, WebClient


def _filename_of(title: str) -> str:
    safe = "".join(ch for ch in title if ch.isprintable() and ch not in '\\/:*?"<>|').strip()
    return f"{safe[:120] or 'download'}.torrent"


class QbDownloadBackend(DownloadBackend):
    """把一条 ``DownloadJob`` 交给 qb."""

    def __init__(self, config: QbConfig, web: WebClient) -> None:
        self._config = config
        self._web = web

    async def add(self, job: DownloadJob) -> DownloadOutcome:
        content: bytes | None = None
        if job.torrent_path is not None:
            content = await asyncio.to_thread(_read_bytes, job.torrent_path)
        client = QbClient(self._config, self._web)
        await client.add_torrent(
            torrent=content,
            magnet=job.magnet if content is None else None,
            filename=_filename_of(job.title),
            savepath=job.savepath,
            category=job.category,
            tags=job.tags,
        )
        return DownloadOutcome(accepted=True, infohash=job.infohash)


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


class Plugin(IntegrationPlugin):
    #: 宿主据此校验 ``plugins.<id>.config``; 不声明就会退回 EmptyPluginConfig, 存配置直接 422.
    config_model = Config

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="local.qbjackett",
            name="qbittorrent + Jackett",
            version="1.0.0",
            capabilities=frozenset({SourceCapability.INTEGRATION}),
            urls=(),
            ui="ui/index.html",
        )

    # --- 装配 ---

    def _config(self, config: BaseModel) -> Config:
        return Config.model_validate(config.model_dump())

    def routes(self, context: PluginContext, config: BaseModel) -> list[PluginRoute]:
        settings = self._config(config)
        staging_dir = context.host.staging_dir if context.host is not None else context.data_dir / "staging"
        handler = Routes(
            context=context,
            config=settings,
            web_client=context.web_client,
            staging_dir=staging_dir,
            data_dir=context.data_dir,
        )
        return [
            PluginRoute(method="POST", path="qb/test", handler=_json(handler.test_qb)),
            PluginRoute(method="POST", path="jackett/test", handler=_json(handler.test_jackett)),
            PluginRoute(method="POST", path="jackett/search", handler=_json(handler.search)),
            PluginRoute(method="GET", path="search/latest", handler=_state(handler.search_latest)),
            PluginRoute(method="POST", path="download", handler=_json(handler.download)),
            PluginRoute(method="GET", path="state", handler=_state(handler.state)),
        ]

    def jobs(self, context: PluginContext, config: BaseModel) -> list[PluginJob]:
        settings = self._config(config)
        if context.host is None:
            # 没有宿主能力就提交不了扫描; 仍然返回空 job, 插件页照常可用.
            return []
        poller = Poller(
            data_dir=context.data_dir,
            config=settings,
            qb=QbClient(settings.qb, context.web_client),
            host=context.host,
        )
        return [
            PluginJob(
                name="qb-completed-poll",
                interval_s=max(15.0, settings.qb.poll_interval_s),
                run=poller.tick,
            )
        ]

    def download_backend(self, context: PluginContext, config: BaseModel) -> DownloadBackend:
        settings = self._config(config)
        return QbDownloadBackend(settings.qb, context.web_client)


def _json(method: Any) -> Any:
    """把 ``dict`` 入参的方法包成 ``PluginRequest`` 处理器."""

    async def handler(request: PluginRequest) -> Any:
        payload = request.json()
        if not isinstance(payload, dict):
            raise PluginHttpError(400, "请求体必须是 JSON 对象")
        return await method(payload)

    return handler


def _state(method: Any) -> Any:
    async def handler(request: PluginRequest) -> Any:
        return await method({})

    return handler


__all__ = ["Plugin", "QbDownloadBackend"]
