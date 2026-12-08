"""受限主机能力: 集成插件接触核心数据的唯一通道.

这里刻意只提供三件事 —— 读媒体库快照、提交扫描、提交下载. 插件拿不到 Repository 实例, 因此
无法绕过任务系统直接写库, 也无法自己派发后继任务; 需要新能力时应先扩展 ``HostServices`` 并写清
权限边界, 而不是把 ``Repository`` 递出去.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..db.models import MediaFileStatus, TaskType
from ..handlers.models import DownloadPayload, RefreshPayload, ScanMode
from .api import DownloadJob, PluginLibrary

if TYPE_CHECKING:
    from pathlib import Path

    from ..db.models import Task
    from ..db.repository import Repository

logger = logging.getLogger(__name__)


class PluginHost:
    """一份 ``HostServices`` 实现, 绑定到某个集成插件 ID."""

    def __init__(self, *, plugin_id: str, repo: Repository, staging_dir: Path) -> None:
        self._plugin_id = plugin_id
        self._repo = repo
        self._staging_dir = staging_dir

    @property
    def staging_dir(self) -> Path:
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        return self._staging_dir

    async def libraries(self) -> tuple[PluginLibrary, ...]:
        libraries = await self._repo.list_libraries()
        return tuple(
            PluginLibrary(
                id=library.id,
                name=library.name or library.path,
                path=library.path,
                video_template=library.video_template,
            )
            for library in libraries
            if library.id is not None
        )

    async def submit_scan(self, library_id: int, *, scrape_pending: bool = True) -> int:
        """提交 REFRESH(scan=add): 只登记新文件, 不删索引, 不整库重扫之外的动作.

        路径在这里显式写成库根: ``RefreshHandler`` 直接按 payload 的 path 遍历, API 层才有的
        ``resolve()`` 不在任务链上.
        """
        library = await self._repo.get_library(library_id)
        if library is None:
            raise ValueError(f"媒体库 {library_id} 不存在")
        payload = RefreshPayload(
            library_id=library_id,
            path=library.path,
            scan={ScanMode.add},
            scrape={MediaFileStatus.PENDING} if scrape_pending else set(),
        )
        task = await self._repo.create_task(TaskType.REFRESH, payload)
        logger.info(
            "plugin submitted scan", extra={"plugin": self._plugin_id, "library_id": library_id, "task_id": task.id}
        )
        return _task_id(task)

    async def submit_download(self, job: DownloadJob) -> int:
        """落一条 DOWNLOAD 任务. 种子路径按 staging 目录核对, 不接受任意绝对路径."""
        torrent_ref = ""
        if job.torrent_path is not None:
            root = self._staging_dir.resolve()
            target = job.torrent_path.resolve()
            if not target.is_relative_to(root):
                raise ValueError("种子文件必须位于 staging 目录内")
            if not target.is_file():
                raise ValueError(f"种子文件不存在: {target.name}")
            torrent_ref = target.name
        if not torrent_ref and not job.magnet:
            raise ValueError("下发必须提供种子文件或磁力链接")

        payload = DownloadPayload(
            provider=self._plugin_id,
            library_id=job.library_id,
            title=job.title,
            savepath=job.savepath,
            tracker=job.tracker,
            infohash=job.infohash,
            torrent_ref=torrent_ref,
            magnet=job.magnet,
            category=job.category,
            tags=list(job.tags),
        )
        task = await self._repo.create_task(TaskType.DOWNLOAD, payload)
        logger.info(
            "plugin submitted download",
            extra={"plugin": self._plugin_id, "library_id": job.library_id, "task_id": task.id},
        )
        return _task_id(task)


def _task_id(task: Task) -> int:
    """``Task.id`` 在主键列上可空; 刚插入的行一定有值, 这里把"不该发生"显式化而不是硬转."""
    if task.id is None:
        raise RuntimeError("任务已创建但未返回 ID")
    return task.id


__all__ = ["PluginHost"]
