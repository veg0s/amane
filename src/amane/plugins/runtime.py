"""集成插件的运行时聚合: 路由表 + 周期任务 + 下载器后端.

一次 rebuild 一份新实例: 与 ``PlaybackFactory`` 同级, 随 ``AppRuntime._rebuild()`` 整体替换,
``start()`` 在异步段起 job, ``aclose()`` 先取消全部 job 再交还给 GC. 单插件的 ``routes()`` /
``jobs()`` / ``download_backend()`` 抛异常只让该插件本轮不可用, 不影响其它插件, 也不阻断 rebuild.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .api import DownloadBackend, IntegrationPlugin, PluginContext, PluginJob, PluginRoute
from .host import PluginHost
from .models import PluginConfig

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ..crawlers.http import HttpClient
    from ..db.repository import Repository
    from ..net.http import WebClient
    from .manager import PluginManager

logger = logging.getLogger(__name__)

#: 单插件同时处理的插件路由请求上限. 超过就排队, 不直接 503: 插件路由通常是用户主动点的.
MAX_CONCURRENT_ROUTES = 8

_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


@dataclass(frozen=True, slots=True)
class RouteMatch:
    """命中的路由与解析出的路径参数."""

    route: PluginRoute
    params: dict[str, str]


def _compile_path(path: str) -> re.Pattern[str]:
    """把插件声明路径编译成正则.

    只支持**整段**占位 ``{name}``: ``{path:path}`` 这类可吞子路径的写法会让插件之间互相抢路径,
    也不利于 404 的语义, 因此不实现.
    """
    normalized = path.strip("/")
    if not normalized:
        return re.compile("")
    parts: list[str] = []
    for segment in normalized.split("/"):
        placeholder = _PLACEHOLDER.fullmatch(segment)
        if placeholder is not None:
            parts.append(f"(?P<{placeholder.group(1)}>[^/]+)")
        else:
            parts.append(re.escape(segment))
    return re.compile("/".join(parts))


class RouteTable:
    """一个插件的路由表; 构造期就做冲突检测, 冲突直接让该插件本轮不可用."""

    def __init__(self, plugin_id: str, routes: Sequence[PluginRoute]) -> None:
        compiled: list[tuple[str, re.Pattern[str], PluginRoute]] = []
        seen: dict[tuple[str, str], PluginRoute] = {}
        for route in routes:
            verb = route.method.strip().upper()
            if verb not in _ALLOWED_METHODS:
                raise ValueError(f"插件路由方法不受支持: {route.method!r}")
            key = (verb, route.path.strip("/"))
            if key in seen:
                raise ValueError(f"插件路由重复声明: {verb} /{key[1]}")
            seen[key] = route
            try:
                pattern = _compile_path(route.path)
            except re.error as exc:
                raise ValueError(f"插件路由路径非法: {route.path!r}") from exc
            compiled.append((verb, pattern, route))
        self.plugin_id = plugin_id
        self.gate = asyncio.Semaphore(MAX_CONCURRENT_ROUTES)
        self._compiled = tuple(compiled)

    def match(self, method: str, subpath: str) -> RouteMatch | None:
        verb = method.strip().upper()
        normalized = subpath.strip("/")
        for candidate_verb, pattern, route in self._compiled:
            if candidate_verb != verb:
                continue
            found = pattern.fullmatch(normalized)
            if found is not None:
                return RouteMatch(route=route, params=dict(found.groupdict()))
        return None

    def __len__(self) -> int:
        return len(self._compiled)


_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


class PluginRuntime:
    """当前这一轮插件目录对应的集成能力集合."""

    def __init__(
        self,
        *,
        manager: PluginManager | None,
        plugin_configs: dict[str, PluginConfig] | None,
        http_client: HttpClient,
        web_client: WebClient,
        data_dir: Path,
        repo: Repository,
    ) -> None:
        self._manager = manager
        self._configs = plugin_configs or {}
        self._http = http_client
        self._web = web_client
        self._data_dir = data_dir
        self._repo = repo
        self._routes: dict[str, RouteTable] = {}
        self._backends: dict[str, DownloadBackend] = {}
        self._jobs: list[tuple[str, PluginJob]] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = False

    # --- 构建 ---

    def build(self) -> None:
        manager = self._manager
        if manager is None:
            return
        for plugin_id in sorted(manager.plugin_ids()):
            plugin = manager.get(plugin_id)
            if not isinstance(plugin, IntegrationPlugin):
                continue
            envelope = self._configs.get(plugin_id, PluginConfig())
            if not envelope.enabled:
                continue
            try:
                config = manager.validate_plugin_config(plugin_id, envelope)
                context = PluginContext(
                    source_id=plugin_id,
                    http_client=self._http,
                    web_client=self._web,
                    data_dir=self._data_dir / "plugins" / plugin_id,
                    host=PluginHost(
                        plugin_id=plugin_id,
                        repo=self._repo,
                        staging_dir=self._data_dir / "download_staging",
                    ),
                )
            except Exception:
                logger.exception("integration plugin unavailable", extra={"plugin": plugin_id})
                continue
            # 三项分别容错: 一个坏掉的 job 不该让设置页也消失 —— 用户正是要靠那个页面改配置.
            table = None
            try:
                table = RouteTable(plugin_id, plugin.routes(context, config))
            except Exception:
                logger.exception("integration plugin routes failed", extra={"plugin": plugin_id})
            backend = None
            try:
                backend = plugin.download_backend(context, config)
            except Exception:
                logger.exception("integration plugin backend failed", extra={"plugin": plugin_id})
            jobs: list[PluginJob] = []
            try:
                jobs = list(plugin.jobs(context, config))
            except Exception:
                logger.exception("integration plugin jobs failed", extra={"plugin": plugin_id})
            if table is not None:
                self._routes[plugin_id] = table
            if backend is not None:
                self._backends[plugin_id] = backend
            self._jobs.extend((plugin_id, job) for job in jobs)

    # --- 查询 ---

    def route_table(self, plugin_id: str) -> RouteTable | None:
        return self._routes.get(plugin_id)

    def download_backend(self, plugin_id: str) -> DownloadBackend | None:
        return self._backends.get(plugin_id)

    def integration_plugin_ids(self) -> tuple[str, ...]:
        return tuple(sorted(set(self._routes) | set(self._backends) | {pid for pid, _ in self._jobs}))

    def job_names(self) -> tuple[str, ...]:
        return tuple(f"{pid}:{job.name}" for pid, job in self._jobs)

    # --- 生命周期 ---

    async def start(self) -> None:
        self._stopping = False
        for plugin_id, job in self._jobs:
            task = asyncio.create_task(self._run_job(plugin_id, job), name=f"plugin-job:{plugin_id}:{job.name}")
            self._tasks.append(task)
        if self._tasks:
            logger.info("plugin jobs started: %d", len(self._tasks))

    async def _run_job(self, plugin_id: str, job: PluginJob) -> None:
        """单 job 循环: 失败指数退避, 但不超过 interval 的 8 倍或 1 小时.

        ``run`` 有超时上限: 一个卡死的 job 不该永久占住一个 task 且再也收不到进度; 超时按失败处理.
        """
        failures = 0
        delay = job.interval_s
        if not job.run_immediately:
            await asyncio.sleep(delay)
        while not self._stopping:
            try:
                async with asyncio.timeout(job.timeout_s):
                    await job.run()
                failures = 0
                delay = job.interval_s
            except asyncio.CancelledError:
                raise
            except Exception:
                failures += 1
                delay = min(job.interval_s * 2**failures, max(job.interval_s * 8, 3600.0))
                logger.exception(
                    "plugin job failed",
                    extra={"plugin": plugin_id, "job": job.name, "failures": failures},
                )
            await asyncio.sleep(delay)

    async def aclose(self) -> None:
        self._stopping = True
        if not self._tasks:
            return
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info("plugin jobs stopped")


__all__ = ["MAX_CONCURRENT_ROUTES", "PluginRuntime", "RouteMatch", "RouteTable"]
