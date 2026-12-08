"""DOWNLOAD: 把种子交给集成插件提供的下载器.

职责边界 (见 docs/dev/task-system.md): 本 handler 只做一件事 —— 调用插件的 ``DownloadBackend``
把种子送进下载器, 并把回执落成结果. 它不派发后继任务, 也不提交扫描: 「下载完成后扫描」是插件
自己的周期任务在做 (qb 的完成状态只有下载器知道), 不在下载链上.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..plugins.api import DownloadJob, DownloadOutcome, PluginHttpError
from .models import DownloadPayload, DownloadResult
from .protocol import TaskHandler, TaskResult

if TYPE_CHECKING:
    from ..plugins.runtime import PluginRuntime

logger = structlog.get_logger()


class DownloadHandler(TaskHandler[DownloadPayload, DownloadResult]):
    """执行一次下发; 下载器不可用时直接失败, 不重试也不排队等待."""

    def __init__(self, plugin_runtime: PluginRuntime | None, *, staging_dir: Path | None = None):
        super().__init__(payload_t=DownloadPayload, result_t=DownloadResult)
        self._plugin_runtime = plugin_runtime
        self._staging_dir = staging_dir

    async def handle(self, payload: DownloadPayload) -> TaskResult[DownloadResult]:
        result = DownloadResult(
            library_id=payload.library_id,
            savepath=payload.savepath,
            tracker=payload.tracker,
            infohash=payload.infohash,
        )
        backend = self._backend(payload.provider)
        if backend is None:
            return TaskResult(success=False, error=f"下载器插件 {payload.provider} 未启用或不可用", result=result)

        torrent_path, error = self._resolve_torrent(payload.torrent_ref)
        if error is not None:
            result.detail = error
            return TaskResult(success=False, error=error, result=result)
        if torrent_path is None and not payload.magnet:
            error = "任务既没有种子文件也没有磁力链接"
            result.detail = error
            return TaskResult(success=False, error=error, result=result)

        job = DownloadJob(
            library_id=payload.library_id,
            savepath=payload.savepath,
            title=payload.title,
            tracker=payload.tracker,
            infohash=payload.infohash,
            torrent_path=torrent_path,
            magnet=payload.magnet,
            category=payload.category,
            tags=tuple(payload.tags),
        )
        try:
            outcome = await backend.add(job)
        except PluginHttpError as exc:
            # detail 是插件写给用户看的话, 原样落进任务错误里.
            result.detail = exc.detail
            return TaskResult(success=False, error=exc.detail, result=result)
        except Exception:
            logger.exception("download backend failed", provider=payload.provider)
            error = "下载器调用失败, 详见服务端日志"
            result.detail = error
            return TaskResult(success=False, error=error, result=result)

        result.accepted = outcome.accepted
        result.detail = outcome.detail
        if outcome.infohash:
            result.infohash = outcome.infohash
        if not outcome.accepted:
            return TaskResult(success=False, error=outcome.detail or "下载器拒绝了该任务", result=result)
        return TaskResult(success=True, result=result)

    def _backend(self, provider: str):
        if self._plugin_runtime is None:
            return None
        return self._plugin_runtime.download_backend(provider)

    def _resolve_torrent(self, ref: str) -> tuple[Path | None, str | None]:
        """staging 只在 ``download_staging`` 下生效; 越界或缺失一律拒绝, 不回退到任意路径."""
        if not ref:
            return None, None
        if self._staging_dir is None:
            return None, "未配置下载暂存目录, 无法使用本地种子文件"
        root = self._staging_dir.resolve()
        target = (root / ref).resolve()
        if not target.is_relative_to(root):
            return None, "种子文件路径越界"
        if not target.is_file():
            return None, "种子文件已被清理, 请重新下发"
        return target, None


__all__ = ["DownloadHandler", "DownloadOutcome"]
