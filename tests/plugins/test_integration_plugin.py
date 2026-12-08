"""Integration plugin API v2: 能力校验、路由表、运行时装配与页面入口."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from amane.config import PluginConfig
from amane.plugin import (
    IntegrationPlugin,
    PluginRequest,
    PluginRoute,
    SourceCapability,
    SourceDescriptor,
)
from amane.plugins.manager import PluginManager
from amane.plugins.packaging import PLUGIN_ENTRY, _require_matching_capabilities, sources_root
from amane.plugins.runtime import PluginRuntime, RouteTable

INTEGRATION_SOURCE = """
from pydantic import BaseModel

from amane.plugin import (
    DownloadBackend,
    DownloadJob,
    DownloadOutcome,
    IntegrationPlugin,
    PluginJob,
    PluginResponse,
    PluginRoute,
    SourceCapability,
    SourceDescriptor,
)


class Config(BaseModel):
    greeting: str = "pong"


class Backend(DownloadBackend):
    async def add(self, job: DownloadJob) -> DownloadOutcome:
        return DownloadOutcome(accepted=True, detail=job.savepath)


class Plugin(IntegrationPlugin):
    config_model = Config

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.demo",
            name="Demo integration",
            capabilities=frozenset({SourceCapability.INTEGRATION}),
            ui="ui/index.html",
        )

    def routes(self, context, config):
        async def ping(request):
            return {"pong": config.greeting}

        async def item(request):
            return PluginResponse(json={"id": request.subpath}, status=201)

        return [
            PluginRoute(method="GET", path="ping", handler=ping),
            PluginRoute(method="POST", path="items/{item_id}", handler=item),
        ]

    def jobs(self, context, config):
        async def tick():
            return None

        return [PluginJob(name="tick", interval_s=3600, run=tick)]

    def download_backend(self, context, config):
        return Backend()
"""


def write_integration_plugin(data_dir: Path, *, plugin_id: str = "acme.demo", body: str = INTEGRATION_SOURCE) -> Path:
    plugin_dir = sources_root(data_dir) / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / PLUGIN_ENTRY).write_text(body, encoding="utf-8")
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(exist_ok=True)
    (ui_dir / "index.html").write_text("<!doctype html><title>demo</title>", encoding="utf-8")
    return plugin_dir


class _StubRepo:
    async def list_libraries(self) -> list[Any]:
        return []


def _runtime(manager: PluginManager, data_dir: Path, configs: dict[str, PluginConfig] | None = None) -> PluginRuntime:
    if configs is None:
        configs = {plugin_id: PluginConfig() for plugin_id in manager.plugin_ids()}
    runtime = PluginRuntime(
        manager=manager,
        plugin_configs=configs,
        http_client=cast(Any, None),
        web_client=cast(Any, None),
        data_dir=data_dir,
        repo=cast(Any, _StubRepo()),
    )
    runtime.build()
    return runtime


async def _noop(request: PluginRequest) -> None:  # pragma: no cover - 仅占位
    return None


# --- 加载与校验 ---


def test_integration_plugin_loads_with_ui(tmp_path: Path) -> None:
    write_integration_plugin(tmp_path)
    manager = PluginManager.discover(tmp_path)

    assert manager.failures == ()
    assert isinstance(manager.get("acme.demo"), IntegrationPlugin)
    descriptor = manager.descriptor("acme.demo")
    assert descriptor is not None
    assert descriptor.supports(SourceCapability.INTEGRATION)
    assert descriptor.ui == "ui/index.html"


def test_integration_without_capability_is_rejected(tmp_path: Path) -> None:
    """基类是集成插件但没声明 integration: 若放过去就会被当成影片来源塞进 CrawlerFactory."""
    body = INTEGRATION_SOURCE.replace(
        "capabilities=frozenset({SourceCapability.INTEGRATION}),",
        "capabilities=frozenset({SourceCapability.FILM_METADATA}),",
    )
    write_integration_plugin(tmp_path, body=body)
    manager = PluginManager.discover(tmp_path)

    assert manager.has_plugin("acme.demo") is False
    assert manager.failures


def test_capability_matrix_is_bidirectional(tmp_path: Path) -> None:
    """能力声明与基类必须一一对应; 这里直接测校验函数, 避免抽象方法先抛 TypeError 掩盖问题."""

    class _Plugin(IntegrationPlugin):
        @classmethod
        def descriptor(cls) -> SourceDescriptor:
            return SourceDescriptor(id="acme.demo", name="Demo")

        def routes(self, context, config):
            return ()

    plugin = _Plugin()
    directory = tmp_path
    (directory / "ui").mkdir()
    (directory / "ui" / "index.html").write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="film_metadata"):
        _require_matching_capabilities(
            plugin,
            SourceDescriptor(
                id="acme.demo",
                name="Demo",
                capabilities=frozenset({SourceCapability.FILM_METADATA}),
            ),
            directory,
        )

    _require_matching_capabilities(
        plugin,
        SourceDescriptor(
            id="acme.demo",
            name="Demo",
            capabilities=frozenset({SourceCapability.INTEGRATION}),
            ui="ui/index.html",
        ),
        directory,
    )


def test_ui_must_live_under_ui_subtree(tmp_path: Path) -> None:
    body = INTEGRATION_SOURCE.replace('ui="ui/index.html"', 'ui="index.html"')
    write_integration_plugin(tmp_path, body=body)
    manager = PluginManager.discover(tmp_path)

    assert manager.has_plugin("acme.demo") is False


def test_ui_entry_must_exist(tmp_path: Path) -> None:
    write_integration_plugin(tmp_path)
    (sources_root(tmp_path) / "acme.demo" / "ui" / "index.html").unlink()
    manager = PluginManager.discover(tmp_path)

    assert manager.has_plugin("acme.demo") is False


def test_descriptor_rejects_traversal_in_ui() -> None:
    with pytest.raises(ValidationError):
        SourceDescriptor(
            id="acme.demo",
            name="Demo",
            capabilities=frozenset({SourceCapability.INTEGRATION}),
            ui="ui/../plugin.py",
        )


# --- 路由表 ---


def test_route_table_matches_method_and_params() -> None:
    table = RouteTable(
        "acme.demo",
        [
            PluginRoute(method="GET", path="ping", handler=_noop),
            PluginRoute(method="POST", path="items/{item_id}", handler=_noop),
            PluginRoute(method="GET", path="", handler=_noop),
        ],
    )

    assert table.match("GET", "ping") is not None
    assert table.match("GET", "ping/") is not None
    assert table.match("POST", "ping") is None
    matched = table.match("post", "items/42")
    assert matched is not None
    assert matched.params == {"item_id": "42"}
    assert table.match("GET", "items/42") is None
    assert table.match("GET", "") is not None
    assert table.match("GET", "items/42/details") is None


def test_route_table_rejects_duplicates() -> None:
    with pytest.raises(ValueError, match="重复"):
        RouteTable(
            "acme.demo",
            [
                PluginRoute(method="GET", path="ping", handler=_noop),
                PluginRoute(method="get", path="/ping", handler=_noop),
            ],
        )


def test_route_table_rejects_unknown_method() -> None:
    with pytest.raises(ValueError, match="方法"):
        RouteTable("acme.demo", [PluginRoute(method="TRACE", path="ping", handler=_noop)])


# --- 运行时 ---


def test_runtime_builds_routes_jobs_and_backend(tmp_path: Path) -> None:
    write_integration_plugin(tmp_path)
    manager = PluginManager.discover(tmp_path)
    runtime = _runtime(manager, tmp_path)

    assert runtime.route_table("acme.demo") is not None
    assert runtime.download_backend("acme.demo") is not None
    assert runtime.job_names() == ("acme.demo:tick",)
    assert runtime.integration_plugin_ids() == ("acme.demo",)


def test_disabled_integration_plugin_gets_no_routes(tmp_path: Path) -> None:
    write_integration_plugin(tmp_path)
    manager = PluginManager.discover(tmp_path)
    runtime = _runtime(manager, tmp_path, {"acme.demo": PluginConfig(enabled=False)})

    assert runtime.route_table("acme.demo") is None
    assert runtime.download_backend("acme.demo") is None
    assert runtime.job_names() == ()
    assert runtime.integration_plugin_ids() == ()


def test_runtime_isolates_broken_plugin(tmp_path: Path) -> None:
    """一个插件的 routes() 抛异常不能影响同目录下另一个插件.

    三项分别容错: 坏掉的只是 routes, 下载器后端照旧装配 —— 一个坏 job/坏路由不该把整个插件
    连设置页一起摘掉, 用户还得靠那个页面把配置改对.
    """
    write_integration_plugin(tmp_path)
    broken = INTEGRATION_SOURCE.replace('id="acme.demo"', 'id="acme.broken"').replace(
        "    def routes(self, context, config):",
        "    def routes(self, context, config):\n        raise RuntimeError('boom')",
    )
    write_integration_plugin(tmp_path, plugin_id="acme.broken", body=broken)
    manager = PluginManager.discover(tmp_path)
    runtime = _runtime(manager, tmp_path)

    assert runtime.route_table("acme.demo") is not None
    assert runtime.route_table("acme.broken") is None
    assert runtime.download_backend("acme.demo") is not None
