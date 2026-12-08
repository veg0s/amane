"""插件自带页面的静态直出: ``/plugin-ui/<插件 ID>/...``.

根目录固定为 ``plugins/sources/<id>/ui/`` —— 不是插件目录本身. 插件目录里还有 ``plugin.py``,
若以插件根为静态根, 一个 ``/plugin-ui/x/plugin.py`` 就能把源码下回来.

本前缀免鉴权, 与 SPA 壳一致 (壳本身也不鉴权, 登录门在 ``/api`` 那层). iframe 内发往 ``/api/*``
的请求会带上 ``amane_token`` cookie, 因为该 cookie 的 path 是 ``/api``.

挂载点在 ``api/spa.py::_RESERVED_PREFIXES`` 里声明 —— 否则 SPA catch-all 会先把它回退成 index.html.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response

from ...plugins.packaging import SOURCES_DIRNAME
from ..deps import RuntimeDep

router = APIRouter(prefix="/plugin-ui", tags=["plugin-ui"])

#: 允许直出的扩展名. 白名单而不是黑名单: 插件目录里可能有 .py/.pyc/.env, 默认一律不出.
ALLOWED_SUFFIXES = frozenset(
    {
        ".html",
        ".htm",
        ".js",
        ".mjs",
        ".css",
        ".json",
        ".svg",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".ico",
        ".gif",
        ".woff",
        ".woff2",
        ".wasm",
        ".map",
        ".txt",
    }
)


@router.get("/{plugin_id}", include_in_schema=False, response_model=None)
@router.get("/{plugin_id}/{file_path:path}", include_in_schema=False, response_model=None)
async def serve_plugin_ui(plugin_id: str, runtime: RuntimeDep, file_path: str = "") -> Response:
    manager = runtime.plugin_manager
    descriptor = manager.descriptor(plugin_id) if manager is not None else None
    if descriptor is None or descriptor.ui is None:
        raise HTTPException(status_code=404, detail="插件没有自带页面")

    envelope = runtime.config.hot.plugins.get(plugin_id)
    if envelope is not None and not envelope.enabled:
        raise HTTPException(status_code=404, detail="插件已禁用")

    if not file_path:
        return RedirectResponse(url=f"/plugin-ui/{plugin_id}/{descriptor.ui}", status_code=307)

    plugin_root = (runtime.config.cold.data_dir / "plugins" / SOURCES_DIRNAME / plugin_id).resolve()
    ui_root = plugin_root / "ui"
    # ``descriptor.ui`` 自带 ``ui/`` 前缀, 因此 URL 里也带它: /plugin-ui/<id>/ui/index.html.
    # 允许的前缀只有 ui/ 子树, 插件源码 (.py) 不在其中.
    target = (plugin_root / file_path).resolve()
    if not target.is_relative_to(ui_root):
        raise HTTPException(status_code=404, detail="文件不存在")
    if target.suffix.lower() not in ALLOWED_SUFFIXES or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    return FileResponse(
        target,
        headers={
            # 插件更新会整棵替换目录, 文件名不带 hash: 每次校验, 命中就 304.
            "Cache-Control": "public, no-cache",
            "X-Content-Type-Options": "nosniff",
            # 同源 iframe 需要能读宿主 cookie 发 /api 请求; 这里不设 X-Frame-Options, 允许嵌入.
        },
    )


__all__ = ["ALLOWED_SUFFIXES", "router"]
